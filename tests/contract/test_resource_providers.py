"""What mandor expects of every resource provider, whatever it is for.

To check another one, add a `Case` for it.
"""

import importlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from mandor.sdk import (
    ApplyResourceRequest,
    CheckStatus,
    ErrorCode,
    MandorError,
    ObservedResource,
    ObserveResourceRequest,
    PlanAction,
    PlanResourceRequest,
    PluginContext,
    ResourcePlan,
    ResourceProvider,
)


@dataclass(frozen=True)
class Case:
    provider: ResourceProvider
    kind: str
    repository_ref: str | None
    spec: Mapping[str, object]
    other: Mapping[str, object]
    """Differs from `spec` in every field it has."""
    invalid: Mapping[str, object]


@pytest.fixture
def github_case(github: Any, tmp_path: Path) -> Case:
    # Imported here, because a provider only has to be there for its own case.
    from mandor.plugins.github.resources import GitHubResources

    context = PluginContext(
        data_path=tmp_path,
        config_path=tmp_path / "mandor.yaml",
        environment={"MANDOR_TOKEN": "github_pat_of_octocat"},
        settings={"credential_ref": "env://MANDOR_TOKEN"},
    )
    return Case(
        GitHubResources(context),
        "label",
        "owner/app",
        spec={"color": "1D76DB", "description": "Ready"},
        other={"color": "ededed"},
        invalid={"colour": "1D76DB"},
    )


@pytest.fixture
def example_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Case:
    """The provider of the example plugin, which knows nothing but the public contract."""
    source = Path(__file__).parents[2] / "docs" / "plugin-api" / "echo" / "src"
    monkeypatch.syspath_prepend(source)
    notes: Any = importlib.import_module("mandor_echo.notes")
    context = PluginContext(
        data_path=tmp_path, config_path=tmp_path / "mandor.yaml", environment={}
    )
    return Case(
        notes.Notes(context),
        "note",
        None,
        spec={"text": "one"},
        other={"text": "two"},
        invalid={"colour": "red"},
    )


@pytest.fixture(params=["github", "example"])
def case(request: pytest.FixtureRequest) -> Case:
    return request.getfixturevalue(f"{request.param}_case")


async def _observe(case: Case, name: str = "ready-dev") -> ObservedResource:
    return await case.provider.observe(
        ObserveResourceRequest(kind=case.kind, name=name, repository_ref=case.repository_ref)
    )


async def _plan(
    case: Case, observed: ObservedResource, spec: Mapping[str, object] | None = None
) -> ResourcePlan:
    wanted = case.spec if spec is None else spec
    return await case.provider.plan(
        PlanResourceRequest(kind=case.kind, name="ready-dev", spec=wanted, observed=observed)
    )


async def _apply(case: Case, plan: ResourcePlan) -> ObservedResource:
    applied = await case.provider.apply(
        ApplyResourceRequest(
            kind=case.kind, name="ready-dev", repository_ref=case.repository_ref, plan=plan
        )
    )
    return applied.observed or await _observe(case)


async def test_kind_is_known(case: Case) -> None:
    kinds = (await case.provider.capabilities()).kinds
    assert kinds[case.kind].can_change
    assert kinds[case.kind].in_repository == (case.repository_ref is not None)


async def test_mandor_has_a_name_there(case: Case) -> None:
    actor = await case.provider.actor()
    assert actor.startswith(f"{case.provider.provider_name}:")
    check = await case.provider.check()
    assert check is not None
    assert check.status is CheckStatus.OK
    assert actor in check.message


async def test_resource_goes_from_nothing_to_its_declaration_and_on(case: Case) -> None:
    missing = await _observe(case)
    assert missing == ObservedResource()

    plan = await _plan(case, missing)
    assert plan.action is PlanAction.CREATE
    assert {change.field for change in plan.changes} == set(case.spec)
    assert {change.before for change in plan.changes} == {None}

    created = await _apply(case, plan)
    assert created.external_ref
    assert created == await _observe(case)
    assert await _plan(case, created) == ResourcePlan(action=PlanAction.NO_CHANGE)

    plan = await _plan(case, created, case.other)
    assert plan.action is PlanAction.UPDATE
    assert {change.field for change in plan.changes} == set(case.other)
    updated = await _apply(case, plan)
    assert updated.external_ref == created.external_ref
    assert (await _plan(case, updated, case.other)).action is PlanAction.NO_CHANGE


async def test_field_that_is_not_declared_may_be_anything(case: Case) -> None:
    created = await _apply(case, await _plan(case, ObservedResource()))
    assert (await _plan(case, created, {})).action is PlanAction.NO_CHANGE
    assert created.spec is not None
    assert set(case.spec) <= set(created.spec)


async def test_comparing_needs_no_vendor(case: Case, github: Any) -> None:
    await _plan(case, ObservedResource())
    with pytest.raises(MandorError) as caught:
        await _plan(case, ObservedResource(), case.invalid)
    assert caught.value.code is ErrorCode.RESOURCE_SPEC_INVALID
    assert next(iter(case.invalid)) in caught.value.message
    assert github.requests == []


async def test_only_what_was_planned_is_changed(case: Case) -> None:
    created = await _apply(case, await _plan(case, ObservedResource()))
    plan = await _plan(case, created, case.other)
    changed = await _apply(case, replace(plan, changes=plan.changes[:1]))
    assert created.spec is not None
    assert changed.spec == {**created.spec, plan.changes[0].field: plan.changes[0].after}
