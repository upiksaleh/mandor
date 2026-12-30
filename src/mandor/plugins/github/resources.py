"""Resources on GitHub that mandor keeps as they are declared."""

import asyncio
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING
from urllib.parse import quote

from pydantic import ValidationError

from mandor.plugins.github.labels import LabelAnswer, wanted_label
from mandor.plugins.github.project_fields import wanted_field
from mandor.plugins.github.settings import SETTINGS, problems_of, read_settings
from mandor.sdk import (
    AppliedResource,
    ApplyResourceRequest,
    CheckResult,
    CheckStatus,
    ErrorCode,
    FieldChange,
    KindCapabilities,
    MandorError,
    ObservedResource,
    ObserveResourceRequest,
    PlanAction,
    PlanResourceRequest,
    PluginContext,
    ResourceCapabilities,
    ResourcePlan,
)

if TYPE_CHECKING:
    from mandor.plugins.github.api import GitHubApi

_PAUSE_SECONDS = 1
_KINDS = {
    "label": KindCapabilities(in_repository=True, can_change=True),
    "project_field": KindCapabilities(in_repository=False, can_change=False),
}
_WANTED: Mapping[str, Callable[[str, Mapping[str, object]], dict[str, object]]] = {
    "label": wanted_label,
    "project_field": wanted_field,
}


class GitHubResources:
    provider_name = "github"
    api_version = "2026-03-10"

    def __init__(self, context: PluginContext) -> None:
        self._context = context
        self._settings = read_settings(context.settings) if context.settings else None
        self._api: GitHubApi | None = None
        self._changed_at: float | None = None

    async def check(self) -> CheckResult | None:
        if self._settings is None:
            return None
        try:
            message, status = f"mandor acts as {await self.actor()}", CheckStatus.OK
        except MandorError as error:
            message = error.message
            status = CheckStatus.WARN if error.retryable else CheckStatus.FAIL
        return CheckResult("github", status, message)

    async def actor(self) -> str:
        return await self._connected().actor()

    async def capabilities(self) -> ResourceCapabilities:
        return ResourceCapabilities(_KINDS)

    async def observe(self, request: ObserveResourceRequest) -> ObservedResource:
        # Here as well, because a change comes right after a last look.
        await self._pause()
        repository = _repository(request)
        path = f"/labels/{quote(request.name, safe='')}"
        label = await self._connected().request(repository, "GET", path, LabelAnswer)
        return label.observed() if label else ObservedResource()

    async def plan(self, request: PlanResourceRequest) -> ResourcePlan:
        wanted = _wanted(request)
        current = request.observed.spec
        if current is None:
            wanted.pop("archived", None)
            changes = [FieldChange(field=f, before=None, after=v) for f, v in wanted.items()]
            return ResourcePlan(action=PlanAction.CREATE, changes=tuple(changes))
        changes = [
            FieldChange(field=field, before=current.get(field), after=value)
            for field, value in wanted.items()
            if current.get(field) != value
        ]
        action = PlanAction.UPDATE if changes else PlanAction.NO_CHANGE
        return ResourcePlan(action=action, changes=tuple(changes))

    async def apply(self, request: ApplyResourceRequest) -> AppliedResource:
        await self._pause()
        repository = _repository(request)
        method, path = "PATCH", f"/labels/{quote(request.name, safe='')}"
        fields = {change.field: change.after for change in request.plan.changes}
        if request.plan.action is PlanAction.CREATE:
            method, path, fields = "POST", "/labels", {"name": request.name, **fields}
        self._changed_at = time.monotonic()
        label = await self._connected().request(repository, method, path, LabelAnswer, fields)
        if label is None:
            # It was there a moment ago. This is how GitHub hides what somebody may not do.
            raise MandorError(
                ErrorCode.ACTOR_NOT_AVAILABLE,
                f"GitHub does not let mandor change labels in {repository}; it needs the "
                'repository permission "Issues", read and write',
            )
        return AppliedResource(observed=label.observed())

    def _connected(self) -> "GitHubApi":
        """Read the credential, but only now that there is a use for it."""
        if self._api is None:
            if self._settings is None:
                raise MandorError(
                    ErrorCode.ACTOR_NOT_AVAILABLE,
                    f"mandor cannot sign in to GitHub; set credential_ref under {SETTINGS}",
                )
            from mandor.plugins.github.api import GitHubApi

            credential = self._context.secret(self._settings.credential_ref)
            self._api = GitHubApi(credential, self._settings.client_id, self.api_version)
        return self._api

    async def _pause(self) -> None:
        """Let a second pass between two changes, as GitHub asks for."""
        if self._changed_at is not None:
            await asyncio.sleep(self._changed_at + _PAUSE_SECONDS - time.monotonic())
            self._changed_at = None


def _wanted(request: PlanResourceRequest) -> dict[str, object]:
    try:
        return _WANTED[request.kind](request.name, request.spec)
    except ValidationError as error:
        problems = [f"spec.{problem}" for problem in problems_of(error)]
    except ValueError as error:
        problems = [str(error)]
    raise MandorError(ErrorCode.RESOURCE_SPEC_INVALID, "; ".join(problems))


def _repository(request: ObserveResourceRequest | ApplyResourceRequest) -> str:
    if request.kind != "label" or request.repository_ref is None:
        raise MandorError(
            ErrorCode.RESOURCE_UNSUPPORTED_OPERATION, f"mandor cannot change a {request.kind} yet"
        )
    return request.repository_ref
