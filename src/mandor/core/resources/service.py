import json
from collections.abc import AsyncGenerator, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.projects.model import Project
from mandor.core.resources.declarations import choose
from mandor.core.resources.model import (
    LifecycleState,
    ListedResource,
    ManagedResource,
    Outcome,
    Ownership,
    PlannedResource,
    ResourceDeclaration,
    ResourceRun,
    after_failure,
    after_reading,
    decide,
    spec_digest,
)
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.resource_provider import (
    ApplyResourceRequest,
    FieldChange,
    ObservedResource,
    ObserveResourceRequest,
    PlanAction,
    PlanResourceRequest,
    ResourcePlan,
    ResourceProvider,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class AppliedChange:
    planned: PlannedResource
    run_id: str | None = None
    """The operation ID of the change. Missing when nothing was sent."""
    error: MandorError | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadResource:
    """A resource as mandor knows it, and how it differs from its declaration."""

    listed: ListedResource
    changes: tuple[FieldChange, ...] = ()
    error: MandorError | None = None
    """Why mandor could not look just now."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _Request:
    """Who asks for what. Without a `run`, nothing is sent to a vendor."""

    item: PlannedResource
    caller: Caller
    command: str
    run: ResourceRun | None = None
    actor: str | None = None


class ResourceService:
    """Never keeps a transaction open while it waits for a vendor."""

    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        providers: Mapping[str, ResourceProvider],
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._providers = providers
        self._clock = clock
        self._ids = ids

    async def bootstrap(
        self, uow: UnitOfWork, declared: Sequence[ResourceDeclaration], caller: Caller
    ) -> None:
        """Make the stored resources match the declared ones, without asking any vendor.

        Writes the difference and one audit record, or nothing when there is no difference. The
        projects have to be up to date already.
        """
        stored = {_identity(resource): resource for resource in await uow.resources.list()}
        projects = await uow.projects.list()
        by_name = {project.name: project for project in projects}
        changes: list[str] = []
        for declaration in declared:
            wanted = self._declared(declaration, by_name[declaration.project])
            current = stored.pop(_identity(wanted), None)
            if current is not None:
                wanted = await self._redeclared(current, wanted)
            if wanted != current:
                await uow.resources.save(wanted)
                changes.append(f"{declaration} {'changed' if current else 'added'}")
        for listed in _listed(stored.values(), projects):
            if listed.resource.lifecycle_state is not LifecycleState.ORPHANED:
                orphan = replace(listed.resource, lifecycle_state=LifecycleState.ORPHANED)
                await uow.resources.save(orphan)
                changes.append(f"{listed} orphaned")
        if changes:
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command="bootstrap_resources",
                    result="succeeded",
                    correlation_id=caller.correlation_id,
                    input_summary=", ".join(changes),
                )
            )

    async def status(
        self, names: Sequence[str] = (), project: str | None = None
    ) -> Sequence[ReadResource]:
        """Tell what mandor knows, also about orphaned resources, without asking any vendor."""
        found: list[ReadResource] = []
        for listed in await self._select(names, project, with_orphans=True):
            resource, changes = listed.resource, ()
            if resource.last_sync_at and resource.lifecycle_state is not LifecycleState.ORPHANED:
                changes = (await self._compared(resource, resource.observed)).changes
            found.append(ReadResource(listed=listed, changes=changes))
        return found

    async def plan(
        self, names: Sequence[str] = (), project: str | None = None, *, adopt: bool = False
    ) -> Sequence[PlannedResource]:
        """Look at the resources and tell what `apply` would do. Stores nothing.

        `adopt` allows it to overwrite what somebody else made.
        """
        return [
            await self._look(listed, adopt=adopt) for listed in await self._select(names, project)
        ]

    async def apply(
        self, planned: Iterable[PlannedResource], caller: Caller
    ) -> AsyncGenerator[AppliedChange]:
        """Carry out what `plan` found, one after another. A failure does not stop the others."""
        actors: dict[str, str] = {}
        for item in planned:
            request = _Request(item=item, caller=caller, command="apply_resource")
            if item.is_change:
                yield await self._change(request, actors)
            else:
                await self._remember(request, item.refusal)
                yield AppliedChange(planned=item, error=item.refusal)

    async def sync(
        self, names: Sequence[str], project: str | None, caller: Caller
    ) -> AsyncGenerator[ReadResource]:
        """Look at the resources and remember what they are like. Changes nothing else."""
        for listed in await self._select(names, project):
            item = await self._look(listed, adopt=False)
            # Whether mandor may change it does not matter here.
            error = item.refusal if item.observed is None else None
            request = _Request(item=item, caller=caller, command="sync_resource")
            resource = await self._remember(request, error)
            yield ReadResource(
                listed=replace(listed, resource=resource), changes=item.changes, error=error
            )

    async def _select(
        self, names: Sequence[str], project: str | None, *, with_orphans: bool = False
    ) -> Sequence[ListedResource]:
        async with self._unit_of_work() as uow:
            projects = await uow.projects.list()
            resources = await uow.resources.list()
        listed = [
            found
            for found in _listed(resources, projects)
            if with_orphans or found.resource.lifecycle_state is not LifecycleState.ORPHANED
        ]
        return sorted(choose(listed, names, project, [p.name for p in projects]), key=str)

    async def _look(self, listed: ListedResource, *, adopt: bool) -> PlannedResource:
        resource, read_at = listed.resource, self._clock.now()
        provider = self._providers[resource.provider]
        if not (await provider.capabilities()).kinds[resource.kind].can_change:
            refusal = MandorError(
                ErrorCode.RESOURCE_UNSUPPORTED_OPERATION,
                f"mandor cannot read or change a {resource.provider} {resource.kind} yet",
            )
            return PlannedResource(
                listed=listed, read_at=read_at, outcome=Outcome.UNSUPPORTED, refusal=refusal
            )
        try:
            observed = await provider.observe(_target(listed))
        except MandorError as error:
            return PlannedResource(
                listed=listed, read_at=read_at, outcome=Outcome.UNREADABLE, refusal=error
            )
        plan = await self._compared(resource, observed)
        outcome, refusal = decide(resource, observed, plan, adopt=adopt)
        return PlannedResource(
            listed=listed,
            read_at=read_at,
            outcome=outcome,
            changes=plan.changes,
            observed=observed,
            refusal=refusal,
        )

    async def _compared(
        self, resource: ManagedResource, observed: ObservedResource
    ) -> ResourcePlan:
        return await self._providers[resource.provider].plan(
            PlanResourceRequest(
                kind=resource.kind,
                name=resource.logical_name,
                spec=resource.desired_spec,
                observed=observed,
            )
        )

    async def _change(self, request: _Request, actors: dict[str, str]) -> AppliedChange:
        item, target = request.item, _target(request.item.listed)
        resource = item.listed.resource
        provider = self._providers[resource.provider]
        try:
            actor = actors.get(resource.provider) or await provider.actor()
        except MandorError as error:
            await self._remember(request, error)
            return AppliedChange(planned=item, error=error)
        actors[resource.provider] = actor
        run = ResourceRun(
            run_id=self._ids.new(IdPrefix.RESOURCE_RUN),
            resource_id=resource.resource_id,
            started_at=self._clock.now(),
        )
        request = replace(request, run=run, actor=actor)
        seen = None
        try:
            await self._begin(request, run)
            # Somebody may have changed it while the operator was reading.
            seen = await provider.observe(target)
            plan = await self._compared(resource, seen)
            if (seen, plan.changes) != (item.observed, item.changes):
                raise _drift("it changed since you were shown what would be done")
            applied = await provider.apply(
                ApplyResourceRequest(
                    kind=target.kind,
                    name=target.name,
                    repository_ref=target.repository_ref,
                    plan=plan,
                )
            )
        except MandorError as error:
            await self._end(request, run, seen, error)
            return AppliedChange(planned=item, run_id=run.run_id, error=error)
        await self._end(request, run, applied.observed, None)
        return AppliedChange(planned=item, run_id=run.run_id)

    async def _begin(self, request: _Request, run: ResourceRun) -> None:
        """Store what is about to happen, so that it can be explained whatever comes next."""
        shown = request.item.listed.resource
        async with self._unit_of_work() as uow:
            resource = await _stored(uow, shown)
            is_orphan = resource.lifecycle_state is LifecycleState.ORPHANED
            declared = (resource.desired_spec, resource.ownership)
            if is_orphan or declared != (shown.desired_spec, shown.ownership):
                raise _drift("its declaration changed since you were shown what would be done")
            await uow.resources.save(replace(resource, lifecycle_state=LifecycleState.PLANNED))
            await uow.resources.save_run(run)
            uow.audit.add(self._audit(request, "started"))
            await uow.commit()

    async def _end(
        self,
        request: _Request,
        run: ResourceRun,
        seen: ObservedResource | None,
        error: MandorError | None,
    ) -> None:
        """Store the outcome. `seen` is what the vendor has now, as far as mandor knows."""
        now = self._clock.now()
        async with self._unit_of_work() as uow:
            resource = await _stored(uow, request.item.listed.resource)
            if seen is not None:
                resource = await self._after_reading(resource, seen, now, by_mandor=error is None)
            elif error is None:
                resource = replace(
                    resource, lifecycle_state=LifecycleState.APPLIED, last_error=None, adopted=True
                )
            if error is not None and error.code is not ErrorCode.RESOURCE_DRIFT_DETECTED:
                resource = after_failure(resource, error)
            code = error.code if error else None
            await uow.resources.save(resource)
            await uow.resources.save_run(replace(run, finished_at=now, error=code))
            uow.audit.add(self._audit(request, "failed" if error else "succeeded", code))
            await uow.commit()

    async def _remember(self, request: _Request, error: MandorError | None) -> ManagedResource:
        """Store what a look told, and why it did not lead to more. Returns what is known now."""
        item = request.item
        async with self._unit_of_work() as uow:
            before = resource = await _stored(uow, item.listed.resource)
            if item.observed is not None:
                resource = await self._after_reading(resource, item.observed, item.read_at)
            # What mandor may not or cannot do yet is no failure of the resource.
            is_failure = error is not None and (
                item.is_change or item.outcome is Outcome.UNREADABLE
            )
            if error and is_failure:
                resource = after_failure(resource, error)
            await uow.resources.save(resource)
            if error:
                result = "failed" if is_failure else "refused"
                uow.audit.add(self._audit(request, result, error.code))
            elif resource.lifecycle_state is not before.lifecycle_state:
                uow.audit.add(self._audit(request, resource.lifecycle_state))
            await uow.commit()
        return resource

    async def _after_reading(
        self,
        resource: ManagedResource,
        observed: ObservedResource,
        at: datetime,
        *,
        by_mandor: bool = False,
    ) -> ManagedResource:
        # Compared again, because the declaration may have changed since the look.
        is_same = (await self._compared(resource, observed)).action is PlanAction.NO_CHANGE
        return after_reading(resource, observed, is_same=is_same, at=at, by_mandor=by_mandor)

    def _declared(self, declaration: ResourceDeclaration, project: Project) -> ManagedResource:
        bindings = {found.spec.name: found.repository_id for found in project.repositories}
        return ManagedResource(
            resource_id=self._ids.new(IdPrefix.RESOURCE),
            project_id=project.project_id,
            repository_id=bindings[declaration.repository] if declaration.repository else None,
            provider=declaration.provider,
            kind=declaration.kind,
            logical_name=declaration.name,
            desired_spec=declaration.spec,
            ownership=declaration.ownership,
        )

    async def _redeclared(
        self, current: ManagedResource, wanted: ManagedResource
    ) -> ManagedResource:
        """Return a stored resource with its new declaration, measured by the last look at it."""
        is_orphan = current.lifecycle_state is LifecycleState.ORPHANED
        declared = (current.desired_spec, current.ownership)
        if not is_orphan and declared == (wanted.desired_spec, wanted.ownership):
            return current
        state = LifecycleState.DECLARED
        if current.last_sync_at is not None:
            plan = await self._compared(wanted, current.observed)
            is_same = plan.action is PlanAction.NO_CHANGE
            state = LifecycleState.IN_SYNC if is_same else LifecycleState.DRIFTED
        return replace(
            current,
            desired_spec=wanted.desired_spec,
            ownership=wanted.ownership,
            lifecycle_state=state,
            last_error=None,
            adopted=current.adopted and wanted.ownership is Ownership.MANAGED,
        )

    def _audit(self, request: _Request, result: str, error: ErrorCode | None = None) -> AuditRecord:
        item, listed = request.item, request.item.listed
        resource, observed = listed.resource, item.observed.spec if item.observed else None
        policy = None
        if request.run:
            policy = "taken over with --adopt" if item.takes_over else "managed by mandor"
        return AuditRecord(
            audit_id=self._ids.new(IdPrefix.AUDIT),
            occurred_at=self._clock.now(),
            requester=request.caller.requester,
            command=request.command,
            result=result,
            correlation_id=request.caller.correlation_id,
            operation_id=request.run.run_id if request.run else None,
            project=listed.project,
            repository=listed.repository.name if listed.repository else None,
            effective_actor=request.actor,
            input_summary=str(listed),
            policy_decision=policy,
            resource_provider=resource.provider,
            resource_kind=resource.kind,
            desired_digest=spec_digest(resource.desired_spec),
            observed_digest=None if observed is None else spec_digest(observed),
            change_plan=_describe(item) if item.changes else None,
            error=error,
        )


def _describe(item: PlannedResource) -> str:
    """Put the changes in one line, such as `update color "ededed" -> "1d76db"`."""
    is_new = item.observed is not None and item.observed.spec is None
    changes = [
        f"{change.field} "
        + ("" if is_new else f"{json.dumps(change.before, ensure_ascii=False)} -> ")
        + json.dumps(change.after, ensure_ascii=False)
        for change in item.changes
    ]
    return f"{'create' if is_new else 'update'} {', '.join(changes)}"


def _drift(reason: str) -> MandorError:
    return MandorError(ErrorCode.RESOURCE_DRIFT_DETECTED, f"{reason}; nothing was changed")


def _target(listed: ListedResource) -> ObserveResourceRequest:
    return ObserveResourceRequest(
        kind=listed.resource.kind,
        name=listed.resource.logical_name,
        repository_ref=listed.repository.external_ref if listed.repository else None,
    )


def _listed(
    resources: Iterable[ManagedResource], projects: Iterable[Project]
) -> Iterator[ListedResource]:
    places = {project.project_id: project for project in projects}
    for resource in resources:
        place = places[resource.project_id]
        repositories = {found.repository_id: found.spec for found in place.repositories}
        repository = repositories[resource.repository_id] if resource.repository_id else None
        yield ListedResource(resource, place.name, repository)


async def _stored(uow: UnitOfWork, resource: ManagedResource) -> ManagedResource:
    found = await uow.resources.find(resource.resource_id)
    if found is None:
        raise LookupError(f"{resource.resource_id} is not stored")
    return found


def _identity(resource: ManagedResource) -> tuple[str, str, str, str | None, str]:
    return (
        resource.project_id,
        resource.provider,
        resource.kind,
        resource.repository_id,
        resource.logical_name,
    )
