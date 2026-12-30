"""A resource provider that keeps notes in files, as if a folder was a vendor."""

import getpass
from pathlib import Path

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


class Notes:
    provider_name = "echo"
    api_version = "1"

    def __init__(self, context: PluginContext) -> None:
        folder = context.settings.get("folder", "notes")
        unknown = context.settings.keys() - {"folder"}
        if unknown or not isinstance(folder, str):
            # Names the key and not the value, which could be a secret in the wrong place.
            key = min(unknown, default="folder")
            message = f"plugins.settings.echo.{key}: only folder is known, and has to be text"
            raise MandorError(ErrorCode.CONFIG_INVALID, message)
        self._folder = context.project_path / folder

    async def check(self) -> CheckResult | None:
        message = f"mandor keeps notes in {self._folder} as {await self.actor()}"
        return CheckResult("echo", CheckStatus.OK, message)

    async def actor(self) -> str:
        return f"echo:{getpass.getuser()}"

    async def capabilities(self) -> ResourceCapabilities:
        note = KindCapabilities(in_repository=False, can_change=True)
        return ResourceCapabilities({"note": note})

    async def observe(self, request: ObserveResourceRequest) -> ObservedResource:
        return self._read(request.name)

    async def plan(self, request: PlanResourceRequest) -> ResourcePlan:
        self._file(request.name)
        for field, value in request.spec.items():
            if field != "text" or not isinstance(value, str):
                raise MandorError(
                    ErrorCode.RESOURCE_SPEC_INVALID, f"spec.{field}: only text is known"
                )
        current = request.observed.spec
        changes = tuple(
            FieldChange(field=field, before=current and current.get(field), after=value)
            for field, value in request.spec.items()
            if current is None or current.get(field) != value
        )
        action = PlanAction.UPDATE if changes else PlanAction.NO_CHANGE
        return ResourcePlan(
            action=PlanAction.CREATE if current is None else action, changes=changes
        )

    async def apply(self, request: ApplyResourceRequest) -> AppliedResource:
        for change in request.plan.changes:
            self._folder.mkdir(exist_ok=True)
            self._file(request.name).write_text(str(change.after))
        return AppliedResource(observed=self._read(request.name))

    def _read(self, name: str) -> ObservedResource:
        file = self._file(name)
        if not file.exists():
            return ObservedResource()
        return ObservedResource(external_ref=name, spec={"text": file.read_text()})

    def _file(self, name: str) -> Path:
        if Path(name).name != name:
            raise MandorError(ErrorCode.RESOURCE_SPEC_INVALID, "name: must be that of a file")
        return self._folder / name
