"""What is special about GitHub: how to sign in, what labels are like, and how it refuses."""

import asyncio
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import mandor.plugins.github.resources as resources
from mandor.plugins.github.project_fields import FieldAnswer
from mandor.plugins.github.resources import GitHubResources
from mandor.sdk import (
    ApplyResourceRequest,
    CheckStatus,
    ErrorCode,
    FieldChange,
    MandorError,
    ObservedResource,
    ObserveResourceRequest,
    PlanAction,
    PlanResourceRequest,
    PluginContext,
    ResourcePlan,
)

TOKEN = "github_pat_of_octocat"
APP = {"client_id": "Iv23liExample", "credential_ref": "env://SECRET"}
USER = {"credential_ref": "env://SECRET"}


def _provider(settings: Mapping[str, object], secret: str, folder: Path) -> GitHubResources:
    return GitHubResources(
        PluginContext(
            data_path=folder,
            config_path=folder / "mandor.yaml",
            environment={"SECRET": secret} if secret else {},
            settings=settings,
        )
    )


@pytest.fixture
def user(github: Any, tmp_path: Path) -> GitHubResources:
    return _provider(USER, TOKEN, tmp_path)


@pytest.fixture
def app(github: Any, tmp_path: Path) -> GitHubResources:
    return _provider(APP, github.private_key, tmp_path)


async def _observe(
    provider: GitHubResources, name: str = "ready-dev", repository: str = "owner/app"
) -> ObservedResource:
    return await provider.observe(
        ObserveResourceRequest(kind="label", name=name, repository_ref=repository)
    )


async def _plan(
    provider: GitHubResources,
    spec: Mapping[str, object],
    observed: ObservedResource | None = None,
    *,
    kind: str = "label",
    name: str = "ready-dev",
) -> ResourcePlan:
    return await provider.plan(
        PlanResourceRequest(
            kind=kind, name=name, spec=spec, observed=observed or ObservedResource()
        )
    )


async def _apply(provider: GitHubResources, plan: ResourcePlan, name: str = "ready-dev") -> Any:
    return await provider.apply(
        ApplyResourceRequest(kind="label", name=name, repository_ref="owner/app", plan=plan)
    )


CREATE = ResourcePlan(
    action=PlanAction.CREATE, changes=(FieldChange(field="color", before=None, after="1d76db"),)
)


async def _refusal(action: Any) -> MandorError:
    with pytest.raises(MandorError) as caught:
        await action
    return caught.value


# Signing in


async def test_token_of_the_app_is_good_for_one_repository_only(
    github: Any, app: GitHubResources
) -> None:
    github.repositories.append("owner/docs")
    for repository in ("owner/app", "owner/docs", "owner/app"):
        await _observe(app, repository=repository)
    asked = [found.body for found in github.requests if found.path.endswith("/access_tokens")]
    assert asked == [
        {"repositories": ["app"], "permissions": {"issues": "write"}},
        {"repositories": ["docs"], "permissions": {"issues": "write"}},
    ]
    assert await app.actor() == "github:octoapp[bot]"


async def test_token_of_a_user_is_enough_to_try_it(github: Any, user: GitHubResources) -> None:
    await _apply(user, CREATE)
    assert await user.actor() == "github:octocat"
    assert github.labels["owner/app"]["ready-dev"]["color"] == "1d76db"


async def test_nothing_is_checked_without_settings(github: Any, tmp_path: Path) -> None:
    provider = _provider({}, "", tmp_path)
    assert await provider.check() is None
    refusal = await _refusal(_observe(provider))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert "plugins.settings.github" in refusal.message
    assert github.requests == []


@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        ({"credential": "env://X"}, "plugins.settings.github.credential: unknown key"),
        ({"client_id": "Iv1"}, "plugins.settings.github.credential_ref: Field required"),
        ({"credential_ref": "ghp_secret"}, "plugins.settings.github.credential_ref: "),
        ({"credential_ref": "vault://ghp_secret"}, "plugins.settings.github.credential_ref: "),
        ({**USER, "client_id": 12345}, "plugins.settings.github.client_id: "),
    ],
)
def test_wrong_setting_is_named_without_its_value(
    tmp_path: Path, settings: dict[str, object], problem: str
) -> None:
    with pytest.raises(MandorError) as caught:
        _provider(settings, "", tmp_path)
    assert caught.value.code is ErrorCode.CONFIG_INVALID
    assert problem in caught.value.message
    assert "ghp_secret" not in caught.value.message
    assert "12345" not in caught.value.message


@pytest.mark.parametrize(
    ("settings", "secret", "reason"),
    [
        (USER, "", "SECRET: the variable is not set"),
        (USER, "ghp_revoked", "GitHub does not accept the credential: 401 Bad credentials"),
        (APP, "ghp_not_a_key", "is not the private key of a GitHub App"),
        ({**APP, "client_id": "Iv23liOther"}, "key", "does not accept the credential: 401"),
        (USER, "key", "the credential is not a token"),
    ],
)
async def test_unusable_credential_is_explained_and_not_shown(
    github: Any, tmp_path: Path, settings: dict[str, object], secret: str, reason: str
) -> None:
    secret = github.private_key if secret == "key" else secret
    provider = _provider(settings, secret, tmp_path)
    check = await provider.check()
    assert check is not None
    assert check.status is CheckStatus.FAIL
    for refusal in (await _refusal(provider.actor()), await _refusal(_observe(provider))):
        assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
        assert not refusal.retryable
        assert reason in refusal.message
        for line in secret.splitlines():
            assert line not in f"{refusal.message} {refusal.details} {check} {provider!r}"
    assert github.changes == []


async def test_app_that_is_not_installed_is_told_from_a_missing_label(
    github: Any, app: GitHubResources, user: GitHubResources
) -> None:
    assert await _observe(app) == await _observe(user) == ObservedResource()
    refusal = await _refusal(_observe(app, repository="owner/other"))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert "the GitHub App is not installed on owner/other" in refusal.message
    refusal = await _refusal(_observe(user, repository="owner/other"))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert "the token cannot see owner/other" in refusal.message


async def test_app_without_the_permission_is_told_which_one(
    github: Any, app: GitHubResources
) -> None:
    github.may_write = False
    refusal = await _refusal(_observe(app))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert "not granted to this installation" in refusal.message
    assert '"Issues", read and write' in refusal.message


@pytest.mark.parametrize("repository", ["app", "owner/app/x", "../app", "owner/..", "a b/c"])
async def test_address_that_is_no_repository_is_never_asked_for(
    github: Any, user: GitHubResources, repository: str
) -> None:
    refusal = await _refusal(_observe(user, repository=repository))
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert github.requests == []


# Labels


@pytest.mark.parametrize("color", ["1d76db", "1D76DB"])
@pytest.mark.parametrize("description", [None, ""])
async def test_capitals_of_a_color_and_an_empty_description_do_not_matter(
    github: Any, user: GitHubResources, color: str, description: str | None
) -> None:
    # GitHub keeps both the way somebody sent them.
    github.make("owner/app", "ready-dev", color=color, description=description)
    observed = await _observe(user)
    for spec in (
        {"color": "1D76DB"},
        {"color": "1d76db", "description": ""},
        {"description": None},
        {},
    ):
        assert (await _plan(user, spec, observed)).action is PlanAction.NO_CHANGE


@pytest.mark.parametrize("name", ["good first issue", "area/ui", "needs:plan", "🚀 a?b#c 100%2F"])
async def test_name_is_sent_as_it_is(github: Any, user: GitHubResources, name: str) -> None:
    assert await _observe(user, name) == ObservedResource()
    await _apply(user, CREATE, name)
    created = await _observe(user, name)
    plan = await _plan(user, {"description": "new"}, created)
    assert (await _apply(user, plan, name)).observed.spec["description"] == "new"
    assert [label["name"] for label in github.labels["owner/app"].values()] == [name]


async def test_label_is_found_whatever_its_capitals_are(github: Any, user: GitHubResources) -> None:
    github.make("owner/app", "Ready-Dev", color="1d76db")
    observed = await _observe(user, "ready-dev")
    assert (await _plan(user, {"color": "1d76db"}, observed)).action is PlanAction.NO_CHANGE


@pytest.mark.parametrize(
    ("spec", "field"),
    [
        ({"color": "#1D76DB"}, "spec.color: "),
        ({"color": "1D76D"}, "spec.color: "),
        ({"color": 123456}, "spec.color: must be six hexadecimal digits in quotes"),
        ({"description": "x" * 101}, "spec.description: "),
        ({"description": 0}, "spec.description: "),
        ({"archived": False}, "spec.archived: unknown key"),
    ],
)
async def test_wrong_label_is_refused_before_github_sees_it(
    github: Any, user: GitHubResources, spec: dict[str, object], field: str
) -> None:
    refusal = await _refusal(_plan(user, spec))
    assert refusal.code is ErrorCode.RESOURCE_SPEC_INVALID
    assert field in refusal.message
    assert github.requests == []


@pytest.mark.parametrize("name", [".", "..", " bug", "bug\n"])
async def test_name_that_github_would_take_for_another_is_refused(
    user: GitHubResources, name: str
) -> None:
    refusal = await _refusal(_plan(user, {"description": "x"}, name=name))
    assert refusal.code is ErrorCode.RESOURCE_SPEC_INVALID


async def test_archived_label_is_different_and_comes_back(
    github: Any, user: GitHubResources
) -> None:
    label = github.make("owner/app", "ready-dev", color="1d76db", **_archived())
    observed = await _observe(user)
    plan = await _plan(user, {"color": "1D76DB"}, observed)
    assert plan.changes == (FieldChange(field="archived", before=True, after=False),)
    await _apply(user, plan)
    assert github.changes == [("PATCH", "/repos/owner/app/labels/ready-dev", {"archived": False})]
    assert label["archived_at"] is None


def _archived() -> dict[str, Any]:
    from fake_github import archived

    return archived(True)


async def test_a_second_passes_between_two_changes(
    github: Any, user: GitHubResources, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(resources, "_PAUSE_SECONDS", 1)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    await _observe(user, "one")
    await _apply(user, CREATE, "one")
    assert waits == []
    # Before the last look, so that nothing can happen between that and the change.
    await _observe(user, "two")
    assert len(waits) == 1
    assert 0 < waits[0] <= 1
    await _apply(user, CREATE, "two")
    assert len(waits) == 1


# Refusals


@pytest.mark.parametrize(
    ("status", "body", "code", "retryable"),
    [
        (401, {"message": "Bad credentials"}, ErrorCode.ACTOR_NOT_AVAILABLE, False),
        (403, {"message": "Resource not accessible"}, ErrorCode.ACTOR_NOT_AVAILABLE, False),
        (404, {"message": "Not Found"}, ErrorCode.ACTOR_NOT_AVAILABLE, False),
        (422, {"message": "Validation Failed", "errors": ["odd"]},
         ErrorCode.RESOURCE_SPEC_INVALID, False),
        (422, {"message": "Validation Failed", "errors": [{"code": "already_exists"}]},
         ErrorCode.RESOURCE_DRIFT_DETECTED, False),
        (410, "<html>gone</html>", ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, False),
        (502, "<html>bad gateway</html>", ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, True),
        (201, {"id": "no label"}, ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, False),
    ],
)  # fmt: skip
async def test_refused_change_has_a_code_that_tells_what_to_do(
    github: Any, user: GitHubResources, status: int, body: Any, code: ErrorCode, retryable: bool,
    capfd: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    github.answer("POST", "/repos/owner/app/labels", status, body)
    refusal = await _refusal(_apply(user, CREATE))
    assert (refusal.code, refusal.retryable) == (code, retryable)
    if isinstance(body, dict) and status not in (201, 404):
        assert body["message"] in refusal.message
    # GitHubKit would write a traceback for each failed attempt.
    assert capfd.readouterr() == ("", "")


async def test_failure_of_github_is_tried_once_more(github: Any, user: GitHubResources) -> None:
    path = "/repos/owner/app/labels/ready-dev"
    github.answer("GET", path, 503)
    refusal = await _refusal(_observe(user))
    assert refusal.retryable
    assert [found.path for found in github.requests].count(path) == 2


async def test_github_that_cannot_be_reached_is_worth_another_try(
    github: Any, user: GitHubResources
) -> None:
    github.close()
    refusal = await _refusal(_observe(user))
    assert refusal.code is ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE
    assert refusal.retryable
    assert refusal.message.startswith("cannot reach GitHub: ConnectError")
    check = await user.check()
    assert check is not None
    assert check.status is CheckStatus.WARN


@pytest.mark.parametrize(
    "path", ["/repos/owner/app/labels/one", "/app/installations/1/access_tokens"]
)
async def test_rate_limit_ends_the_command_and_not_the_patience_of_github(
    github: Any, app: GitHubResources, path: str
) -> None:
    reset = int(time.time()) + 3000
    limit = {"x_ratelimit_remaining": "0", "x_ratelimit_reset": str(reset)}
    method = "POST" if path.endswith("tokens") else "GET"
    github.answer(method, path, 403, {"message": "API rate limit exceeded"}, **limit)
    started = time.monotonic()
    refusal = await _refusal(_observe(app, "one"))
    assert time.monotonic() - started < 5
    assert refusal.code is ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE
    assert refusal.retryable
    assert datetime.fromtimestamp(reset, UTC).isoformat() in refusal.message
    # GitHub may ban whoever goes on asking.
    asked = len(github.requests)
    assert (await _refusal(_observe(app, "two"))).message == refusal.message
    assert len(github.requests) == asked


# Fields of GitHub Projects


async def test_documented_project_field_can_be_read(tmp_path: Path) -> None:
    from fake_github import example

    provider = _provider({}, "", tmp_path)
    observed = {
        field["name"]: FieldAnswer.model_validate(field).observed()
        for field in example("project-fields")
    }
    assert observed["Team notes"] == ObservedResource(
        external_ref="24680", spec={"data_type": "text"}
    )
    assert len({found.external_ref for found in observed.values()}) == 6
    for name, action in (("Team notes", PlanAction.NO_CHANGE), ("Due date", PlanAction.UPDATE)):
        plan = await _plan(provider, {"data_type": "text"}, observed[name], kind="project_field")
        assert plan.action is action


async def test_project_field_is_only_checked_so_far(github: Any, user: GitHubResources) -> None:
    kind = (await user.capabilities()).kinds["project_field"]
    assert (kind.can_change, kind.in_repository) == (False, False)
    for spec in ({}, {"data_type": "colour"}, {"data_type": "text", "options": []}):
        refusal = await _refusal(_plan(user, spec, kind="project_field"))
        assert refusal.code is ErrorCode.RESOURCE_SPEC_INVALID
    request = ObserveResourceRequest(kind="project_field", name="x", repository_ref=None)
    refusal = await _refusal(user.observe(request))
    assert refusal.code is ErrorCode.RESOURCE_UNSUPPORTED_OPERATION
    assert github.requests == []
