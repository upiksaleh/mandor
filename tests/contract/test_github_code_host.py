"""Who mandor can be on GitHub, what each of them may do, and what GitHub gets to see."""

import asyncio
import json
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from mandor.plugins.github.code_host import GitHubCodeHost
from mandor.sdk import (
    CheckStatus,
    CreateRequest,
    ErrorCode,
    MandorError,
    NewComment,
    NewIssue,
    NewItem,
    NewPullRequest,
    PluginContext,
    ReviewComment,
    ReviewSubmission,
)

TOKEN = "github_pat_of_octocat"
APP: dict[str, object] = {"client_id": "Iv23liExample", "credential_ref": "env://KEY"}
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)

ISSUE = NewIssue(title="Export fails", body="It does.", labels=("bug",))
COMMENT = NewComment(number=1, body="On it.")
PULL = NewPullRequest(title="fix: export", body="Done.", head="fix/1", base="main", closes=1)

HostFactory = Callable[..., GitHubCodeHost]


@pytest.fixture
def host(github: Any, tmp_path: Path) -> HostFactory:
    """Create hosts that share a data folder, as the processes of one installation do."""
    tools = tmp_path / "tools"
    tools.mkdir()
    gh = tools / "gh"
    gh.write_text(f'#!/bin/sh\n[ "$*" = "auth token --hostname github.com" ] && echo {TOKEN}\n')
    gh.chmod(0o755)

    def create(settings: Mapping[str, object] = APP, **environment: str) -> GitHubCodeHost:
        known = {"KEY": github.private_key, "PATH": f"{tools}:/usr/bin:/bin"}
        return GitHubCodeHost(
            PluginContext(
                data_path=tmp_path,
                config_path=tmp_path / "mandor.yaml",
                environment={**known, **environment},
                settings=settings,
            )
        )

    return create


def _request(item: NewItem, identity: str | None = None, marker: str = "act_1") -> CreateRequest:
    return CreateRequest(repository_ref="owner/app", item=item, marker=marker, identity=identity)


async def _refusal(action: Any) -> MandorError:
    with pytest.raises(MandorError) as caught:
        await action
    return caught.value


async def _log_in(host: HostFactory) -> list[tuple[str, str]]:
    shown: list[tuple[str, str]] = []
    assert await host().log_in(lambda *seen: shown.append(seen)) == "github:octocat via octoapp"
    return shown


def _age(tmp_path: Path, **lifetime: float) -> None:
    """Make the stored login end earlier or later."""
    file = tmp_path / "github-user.json"
    login = json.loads(file.read_text())
    login["expires_at"] = (datetime.now(UTC) + timedelta(**lifetime)).isoformat()
    file.write_text(json.dumps(login))


def _files(folder: Path) -> list[str]:
    return sorted(file.name for file in folder.iterdir() if file.is_file())


# What a token is good for


async def test_token_of_the_app_only_allows_what_the_action_needs(
    github: Any, host: HostFactory
) -> None:
    app = host()
    for item in (ISSUE, COMMENT, PULL):
        await app.create(_request(item))
    await app.requested_changes("owner/app", 2, None)
    await app.git_access("owner/app", "bot")
    asked = [found.body for found in github.requests if found.path.endswith("/access_tokens")]
    assert [body["repositories"] for body in asked] == [["app"]] * len(asked)
    assert [body["permissions"] for body in asked] == [
        {"issues": "write"},
        {"issues": "write", "pull_requests": "write"},
        {"pull_requests": "write", "contents": "read"},
        {"pull_requests": "read"},
        {"contents": "write"},
        # To link the commits to the bot, GitHub is asked for its number.
        {"contents": "write"},
    ]


async def test_permission_the_app_lacks_is_named(github: Any, host: HostFactory) -> None:
    github.permissions = {"issues": "write"}
    await host().create(_request(ISSUE))
    assert await host().actor(_request(ISSUE)) == "github:octoapp[bot]"
    # Known before anything is made, because the work is pushed first.
    for action in (host().actor, host().create):
        refusal = await _refusal(action(_request(PULL)))
        assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
        assert '"Pull requests", read and write, and "Contents", read-only' in refusal.message
    refusal = await _refusal(host().git_access("owner/app", "bot"))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert '"Contents", read and write' in refusal.message
    assert len(github.items["owner/app"]) == 1


# Who does what


@pytest.mark.parametrize(
    ("act_as", "expected"),
    [
        ({}, ["octoapp[bot]"] * 3),
        ({"default": "user"}, ["octocat"] * 3),
        ({"issue": "user"}, ["octocat", "octoapp[bot]", "octoapp[bot]"]),
        ({"default": "user", "pull_request": "bot"}, ["octocat", "octocat", "octoapp[bot]"]),
    ],
)
async def test_settings_choose_the_identity_of_each_kind(
    github: Any, host: HostFactory, act_as: dict[str, str], expected: list[str]
) -> None:
    found = host({**APP, "act_as": act_as})
    for item, login in zip((ISSUE, COMMENT, PULL), expected, strict=True):
        assert await found.actor(_request(item)) == f"github:{login}"
        await found.create(_request(item))
    issue, pull = github.items["owner/app"]
    [comment] = github.comments["owner/app", 1]
    assert [made["user"]["login"] for made in (issue, comment, pull)] == expected


@pytest.mark.parametrize("item", [ISSUE, COMMENT, PULL])
async def test_command_wins_over_the_settings(
    github: Any, host: HostFactory, item: NewItem
) -> None:
    github.add_issue("owner/app", _octocat())
    assert await host().actor(_request(item, "user")) == "github:octocat"
    assert (await _refusal(host().actor(_request(item, "boss")))).message == (
        "there is no identity boss; choose bot, user-bot, or user"
    )


def _octocat() -> Any:
    from fake_github import Access

    return Access("octocat")


async def test_operator_can_do_without_an_app(github: Any, host: HostFactory) -> None:
    alone = host({"act_as": {"default": "user"}})
    created = await alone.create(_request(ISSUE))
    assert (created.number, created.url) == (1, "https://github.com/owner/app/issues/1")
    refusal = await _refusal(alone.create(_request(ISSUE, "bot")))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert "set credential_ref under plugins.settings.github" in refusal.message
    assert (
        "set client_id"
        in (await _refusal(host({"credential_ref": "env://KEY"}).log_in(lambda *_: None))).message
    )


@pytest.mark.parametrize(
    ("act_as", "problem"),
    [
        ({"default": "boss"}, "act_as.default: "),
        ({"label": "bot"}, "act_as.label: unknown key"),
        ("bot", "act_as: "),
    ],
)
def test_unknown_identity_is_refused_at_once(
    host: HostFactory, act_as: object, problem: str
) -> None:
    with pytest.raises(MandorError) as caught:
        host({**APP, "act_as": act_as})
    assert caught.value.code is ErrorCode.CONFIG_INVALID
    assert f"plugins.settings.github.{problem}" in caught.value.message


# The operator, signed in with gh


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        (None, "cannot run gh"),
        ("#!/bin/sh\necho no oauth token >&2; exit 1\n", "gh is not signed in"),
        ("#!/bin/sh\nexit 0\n", "gh is not signed in"),
    ],
)
async def test_missing_gh_only_stops_what_the_user_does(
    github: Any, host: HostFactory, tmp_path: Path, script: str | None, reason: str
) -> None:
    gh = tmp_path / "tools" / "gh"
    gh.unlink()
    if script:
        gh.write_text(script)
        gh.chmod(0o755)
    found = host({**APP, "act_as": {"issue": "user"}}, PATH=str(tmp_path / "tools"))
    refusal = await _refusal(found.create(_request(ISSUE)))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert reason in refusal.message
    assert "run `gh auth login`" in refusal.message
    assert github.items == {}
    await found.create(_request(PULL))
    # To push as the operator, git is enough.
    assert await found.git_access("owner/app", None) is None


# The operator through the App


async def test_login_shows_a_code_and_waits_for_it(
    github: Any, host: HostFactory, tmp_path: Path
) -> None:
    assert await _log_in(host) == [(f"{github.url}login/device", "WDJB-MJHT")]
    assert github.polls == []
    file = tmp_path / "github-user.json"
    assert file.stat().st_mode & 0o777 == 0o600
    await host().create(_request(ISSUE, "user-bot"))
    [issue] = github.items["owner/app"]
    assert issue["user"]["login"] == "octocat"
    assert issue["performed_via_github_app"]["slug"] == "octoapp"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("access_denied", "you cancelled it on GitHub"),
        ("expired_token", "the code was not entered in time"),
        ("something_new", "GitHub answered something_new"),
    ],
)
async def test_login_that_fails_leaves_the_old_one(
    github: Any, host: HostFactory, tmp_path: Path, answer: str, reason: str
) -> None:
    await _log_in(host)
    before = (tmp_path / "github-user.json").read_text()
    github.polls = ["authorization_pending", answer]
    refusal = await _refusal(host().log_in(lambda *_: None))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert reason in refusal.message
    assert (tmp_path / "github-user.json").read_text() == before


async def test_login_the_app_does_not_allow_says_where_to_allow_it(
    github: Any, host: HostFactory
) -> None:
    github.has_device_flow = False
    refusal = await _refusal(host().log_in(lambda *_: None))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert 'select "Enable Device Flow"' in refusal.message
    unknown = host({**APP, "client_id": "Iv23liOther"})
    assert "there is no GitHub App" in (await _refusal(unknown.log_in(lambda *_: None))).message


@pytest.mark.parametrize("problem", ["absent", "ended", "taken back", "damaged", "other app"])
async def test_user_bot_without_a_login_says_how_to_get_one(
    github: Any, host: HostFactory, tmp_path: Path, problem: str
) -> None:
    file, settings = tmp_path / "github-user.json", dict(APP)
    if problem != "absent":
        await _log_in(host)
    if problem in ("ended", "taken back"):
        github.end_logins()
    if problem == "ended":
        _age(tmp_path, hours=-1)
    if problem == "damaged":
        file.write_text('{"access_token": "ghu_')
    if problem == "other app":
        settings["client_id"] = "Iv23liOther"
    refusal = await _refusal(host(settings).create(_request(ISSUE, "user-bot")))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert "run `mandor github login`" in refusal.message
    assert "ghu_" not in refusal.message
    assert github.items == {}


async def test_token_is_renewed_before_it_ends(
    github: Any, host: HostFactory, tmp_path: Path
) -> None:
    await _log_in(host)
    file = tmp_path / "github-user.json"
    first = json.loads(file.read_text())
    _age(tmp_path, minutes=30)
    await host().create(_request(ISSUE, "user-bot"))
    assert json.loads(file.read_text())["access_token"] == first["access_token"]
    _age(tmp_path, minutes=4)
    await host().create(_request(ISSUE, "user-bot"))
    second = json.loads(file.read_text())
    assert second["access_token"] != first["access_token"]
    assert file.stat().st_mode & 0o777 == 0o600
    assert _files(tmp_path) == ["github-user.json", "github-user.lock"]


RENEW = """
import asyncio, os, sys
from pathlib import Path
import mandor.plugins.github.api as api
from mandor.plugins.github.user_login import UserLogin
api.BASE_URL = api.WEB_URL = sys.argv[1]
print("ready", flush=True)
sys.stdin.readline()
asyncio.run(UserLogin(Path(sys.argv[2]), "Iv23liExample").token())
"""


async def test_processes_do_not_end_each_others_login(
    github: Any, host: HostFactory, tmp_path: Path
) -> None:
    await _log_in(host)
    _age(tmp_path, minutes=-1)
    pipe = asyncio.subprocess.PIPE
    others = [
        await asyncio.create_subprocess_exec(
            *(sys.executable, "-c", RENEW, github.url, str(tmp_path)),
            stdin=pipe,
            stdout=pipe,
            stderr=pipe,
        )
        for _ in range(4)
    ]
    for process in others:
        assert process.stdout is not None
        assert await process.stdout.readline() == b"ready\n"
    ended = await asyncio.gather(*(process.communicate(b"go\n") for process in others))
    assert [errors for _, errors in ended] == [b""] * 4
    renewals = [
        found
        for found in github.requests
        if (found.body or {}).get("grant_type") == "refresh_token"
    ]
    assert len(renewals) == 1
    await host().create(_request(ISSUE, "user-bot"))


async def test_logout_forgets_the_login(host: HostFactory, tmp_path: Path) -> None:
    await _log_in(host)
    assert await host().log_out() is True
    assert not (tmp_path / "github-user.json").exists()
    assert await host().log_out() is False


async def test_doctor_hears_about_every_identity_but_the_bot(
    github: Any, host: HostFactory
) -> None:
    assert await host().check() == ()
    assert await host({}).check() == ()
    both = host({**APP, "act_as": {"issue": "user", "pull_request": "user-bot"}})
    user, user_bot = await both.check()
    assert (user.name, user.status, user.message) == (
        "github user",
        CheckStatus.OK,
        "mandor acts as github:octocat",
    )
    assert (user_bot.name, user_bot.status) == ("github user-bot", CheckStatus.FAIL)
    assert "run `mandor github login`" in user_bot.message
    await _log_in(host)
    assert [result.message for result in await both.check()] == [
        "mandor acts as github:octocat",
        "mandor acts as github:octocat via octoapp",
    ]


async def test_no_object_shows_a_token(github: Any, host: HostFactory, tmp_path: Path) -> None:
    await _log_in(host)
    stored = json.loads((tmp_path / "github-user.json").read_text())
    found = host({**APP, "act_as": {"push": "user-bot"}})
    access = await found.git_access("owner/app", None)
    assert access is not None
    assert access.token.reveal() == stored["access_token"]
    shown = f"{access!r} {found!r} {vars(found)!r} {vars(found._identities)!r}"
    assert stored["access_token"] not in shown
    assert github.private_key[100:140] not in shown


# Issues, comments, and pull requests


async def test_marker_is_at_the_end_of_the_text_and_not_in_a_pull_request(
    github: Any, host: HostFactory
) -> None:
    for item in (ISSUE, COMMENT, PULL):
        await host().create(_request(item))
    issue, pull = github.items["owner/app"]
    [comment] = github.comments["owner/app", 1]
    assert issue["body"] == "It does.\n\n<!-- mandor:act_1 -->"
    assert comment["body"] == "On it.\n\n<!-- mandor:act_1 -->"
    assert pull["body"] == "Closes #1\n\nDone."
    assert [label["name"] for label in issue["labels"]] == ["bug"]
    assert (pull["head"]["ref"], pull["base"]["ref"], pull["draft"]) == ("fix/1", "main", False)


async def test_comment_can_be_about_a_pull_request(github: Any, host: HostFactory) -> None:
    # Which takes another right than one about an issue.
    created = await host().create(_request(PULL))
    comment = _request(NewComment(number=created.number, body="On it."))
    assert await host().find(comment, LONG_AGO) is None
    made = await host().create(comment)
    assert await host().find(comment, LONG_AGO) == made
    assert len(github.comments["owner/app", created.number]) == 1


async def test_text_that_is_too_long_is_cut_and_keeps_its_marker(
    github: Any, host: HostFactory
) -> None:
    long = "ä" * 70_000
    await host().create(_request(NewIssue(title="x", body=long)))
    await host().create(_request(NewPullRequest(title="x", body=long, head="a", base="main")))
    issue, pull = github.items["owner/app"]
    assert issue["body"].endswith("(cut here, there is more)\n\n<!-- mandor:act_1 -->")
    assert pull["body"].endswith("(cut here, there is more)")
    assert [len(made["body"]) for made in (issue, pull)] == [65_536, 65_536]


@pytest.mark.parametrize("item", [ISSUE, COMMENT, PULL])
async def test_item_is_found_among_many_others(
    github: Any, host: HostFactory, item: NewItem
) -> None:
    await host().create(_request(ISSUE, marker="act_0"))
    created = await host().create(_request(item))
    for number in range(120):
        github.add_issue("owner/app", _octocat(), body=f"<!-- mandor:act_{number + 100} -->")
    await host().create(_request(COMMENT, marker="act_10"))
    assert await host().find(_request(item), LONG_AGO) == created


@pytest.mark.parametrize("item", [ISSUE, COMMENT])
async def test_clock_that_is_ahead_hides_nothing(
    github: Any, host: HostFactory, item: NewItem
) -> None:
    await host().create(_request(ISSUE, marker="act_0"))
    created = await host().create(_request(item))
    started_at = datetime.now(UTC) + timedelta(minutes=30)
    assert await host().find(_request(item), started_at) == created


@pytest.mark.parametrize("item", [ISSUE, COMMENT, PULL])
async def test_item_that_was_never_made_is_not_found(
    github: Any, host: HostFactory, item: NewItem
) -> None:
    await host().create(_request(ISSUE, marker="act_10"))
    other = NewPullRequest(title="x", body="", head="fix/10", base="main")
    await host().create(_request(other))
    assert await host().find(_request(item), LONG_AGO) is None


async def test_closed_pull_request_is_not_used_again(github: Any, host: HostFactory) -> None:
    await host().create(_request(PULL))
    github.items["owner/app"][0]["state"] = "closed"
    assert await host().find(_request(PULL), LONG_AGO) is None


async def test_comment_on_nothing_is_told_from_a_missing_right(
    github: Any, host: HostFactory
) -> None:
    for action in (host().create, lambda r: host().find(r, LONG_AGO)):
        refusal = await _refusal(action(_request(NewComment(number=9, body="x"))))
        assert refusal.code is ErrorCode.RESOURCE_NOT_FOUND
        assert "owner/app" in refusal.message
    github.answer("POST", "/repos/owner/app/issues", 404)
    refusal = await _refusal(host().create(_request(ISSUE)))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert "GitHub does not let bot do this in owner/app" in refusal.message


# Broken connections


async def test_only_what_does_no_harm_is_repeated_here(github: Any, host: HostFactory) -> None:
    github.lost = [
        ("GET", "/app"),
        ("GET", "/repos/owner/app/installation"),
        ("POST", "/app/installations/1/access_tokens"),
    ]
    assert await host().actor(_request(ISSUE)) == "github:octoapp[bot]"
    await host().create(_request(ISSUE))
    assert github.lost == []
    path = "/repos/owner/app/issues"
    github.lost = [("POST", path)]
    refusal = await _refusal(host().create(_request(ISSUE, marker="act_2")))
    assert (refusal.code, refusal.retryable) == (ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, True)
    github.answer("POST", path, 502, "<html>bad gateway</html>")
    before = len(github.requests)
    assert (await _refusal(host().create(_request(ISSUE, marker="act_3")))).retryable
    assert [r.path for r in github.requests[before:]].count(path) == 1
    assert len(github.items["owner/app"]) == 2


async def test_connection_that_stays_broken_is_given_up(github: Any, host: HostFactory) -> None:
    github.lost = [("GET", "/app")] * 9
    refusal = await _refusal(host().actor(_request(ISSUE)))
    assert refusal.retryable
    assert "cannot reach GitHub" in refusal.message
    assert len(github.lost) == 5


# Reviews


async def test_newest_review_of_somebody_with_a_say_counts(github: Any, host: HostFactory) -> None:
    await host().create(_request(PULL))
    place = ("owner/app", 1)
    assert await host().requested_changes(*place, None) is None
    github.add_review(*place, "stranger", by="somebody", association="NONE")
    github.add_review(*place, "contributor", by="somebody", association="CONTRIBUTOR")
    github.add_review(*place, "only a remark", state="COMMENTED")
    assert await host().requested_changes(*place, None) is None
    github.add_review(*place, "first", by="ada", association="OWNER")
    for _ in range(100):
        github.add_review(*place, "fine", state="APPROVED")
    github.add_review(
        *place,
        "second",
        {"path": "a.py", "line": 12, "original_line": 10, "body": "rename\nthis"},
        {"path": "b.py", "line": None, "original_line": 3, "body": "gone by now"},
        {"path": "c.py", "body": "the whole file"},
        by="grace",
        association="MEMBER",
    )
    github.add_review(*place, "stranger again", by="somebody", association="NONE")
    found = await host().requested_changes(*place, None)
    assert found is not None
    assert (found.author, found.body) == ("github:grace", "second")
    assert found.comments == (
        ReviewComment(path="a.py", line=12, body="rename\nthis"),
        ReviewComment(path="b.py", line=3, body="gone by now"),
        ReviewComment(path="c.py", line=None, body="the whole file"),
    )


async def test_review_of_nothing_is_reported(host: HostFactory) -> None:
    refusal = await _refusal(host().requested_changes("owner/app", 9, None))
    assert refusal.code is ErrorCode.RESOURCE_NOT_FOUND


async def test_people_can_be_requested_to_review_a_pull_request(
    github: Any, host: HostFactory
) -> None:
    await host().create(_request(PULL))
    await host().request_review("owner/app", 1, ("ada", "grace"), None)
    request = [found for found in github.requests if found.path.endswith("/requested_reviewers")]
    assert request[-1].body == {"reviewers": ["ada", "grace"]}


async def test_a_pull_request_author_gets_a_comment_instead_of_a_review(
    github: Any, host: HostFactory
) -> None:
    github.add_pull("owner/app", "fix/1", by="octoapp[bot]")
    found = await host().submit_review(
        "owner/app", 1, ReviewSubmission(verdict="request_changes", body="Please fix it."), None
    )
    [review] = github.reviews["owner/app", 1]
    assert found.url == review["html_url"]
    assert review["state"] == "COMMENTED"
    assert review["body"] == "Please fix it."


async def test_review_comments_outside_the_diff_are_put_in_the_body(
    github: Any, host: HostFactory
) -> None:
    github.add_pull("owner/app", "fix/1", by="octocat")
    await host().submit_review(
        "owner/app",
        1,
        ReviewSubmission(
            verdict="request_changes",
            body="Please fix it.",
            comments=(
                ReviewComment(path="a.py", line=2, body="inline"),
                ReviewComment(path="missing.py", line=9, body="whole file is missing"),
            ),
        ),
        None,
    )
    [request] = [
        found
        for found in github.requests
        if found.path.endswith("/reviews") and found.method == "POST"
    ]
    assert request.body["comments"] == [
        {"path": "a.py", "line": 2, "side": "RIGHT", "body": "inline"}
    ]
    assert "missing.py:9: whole file is missing" in request.body["body"]


# Git


async def test_git_gets_an_author_only_for_the_bot(
    github: Any, host: HostFactory, tmp_path: Path
) -> None:
    bot = await host().git_access("owner/app", "bot")
    assert bot is not None
    assert bot.actor == "github:octoapp[bot]"
    assert bot.author == ("octoapp[bot]", "4711+octoapp[bot]@users.noreply.github.com")
    assert (bot.username, bot.url) == ("x-access-token", f"{github.url}owner/app.git")
    await _log_in(host)
    user_bot = await host({**APP, "act_as": {"push": "user-bot"}}).git_access("owner/app", None)
    assert user_bot is not None
    assert (user_bot.actor, user_bot.author) == ("github:octocat via octoapp", None)
    assert await host().git_access("owner/app", None) is None
    assert await host({}).git_access("owner/app", None) is None


async def test_doctor_names_only_missing_ci_permissions(github: Any, host: HostFactory) -> None:
    github.permissions.update(checks="read")
    checks, actions = await host({**APP, "events": "poll"}).check(("owner/app",))
    assert checks.status is CheckStatus.OK
    assert actions.status is CheckStatus.WARN and '"Actions", read-only' in actions.message
