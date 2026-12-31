import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace

from mandor.core.actions.model import (
    ActionState,
    ExternalAction,
    action_key,
    kind_of,
)
from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.events.model import WorkItem
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import Operation, OperationState, operation_not_found
from mandor.core.operations.publish import OperationPublish, branch_of, require_other_branch
from mandor.core.projects.model import Project, RepositoryBinding
from mandor.core.projects.resolution import resolve_project, resolve_repository
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.sdk.code_host import (
    CodeHost,
    Created,
    CreateRequest,
    NewComment,
    NewIssue,
    NewItem,
    NewPullRequest,
    NewReview,
    Review,
    ReviewRequest,
    ReviewSubmission,
    RiskLabel,
)
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.runner import Runner

_PAUSES = (1, 2, 4)
"""Seconds before each new attempt when a connection broke."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Place:
    """Where to act, and as whom. The operation of a workflow already says where."""

    operation_id: str | None = None
    project: str | None = None
    repository: str | None = None
    identity: str | None = None
    once_for: str | None = None
    """What mandor itself acts for. It then happens once, as it does for an operation."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _Target:
    project: Project
    repository: RepositoryBinding
    operation: Operation | None
    work_item: WorkItem | None
    host: CodeHost
    policy: str
    """Why this may happen."""


class ActionService:
    """Makes issues, comments, and pull requests. A workflow gets each of them once.

    Never keeps a transaction open while it waits for a code host.
    """

    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        hosts: Mapping[str, CodeHost],
        operation_publish: OperationPublish,
        runner: Runner,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._hosts = hosts
        self._operation_publish = operation_publish
        self._runner = runner
        self._clock = clock
        self._ids = ids

    async def create(self, item: NewItem, place: Place, caller: Caller) -> ExternalAction:
        """Make something, or return what an earlier attempt of the same operation made."""
        return await self._create(item, await self._target(place), place, caller)

    async def open_pull_request(
        self,
        title: str,
        body: str,
        place: Place,
        caller: Caller,
        *,
        branch: str | None = None,
        closes: int | None = None,
        is_draft: bool = False,
        reviewers: tuple[str, ...] = (),
    ) -> ExternalAction:
        """Open a pull request for a branch, or return the one that is open already.

        In a workflow, the work of its operation is committed with the title and pushed first.
        Every part of this can be repeated.
        """
        target = await self._target(place)
        repository, operation = target.repository.spec, target.operation
        if operation and branch is None:
            branch = branch_of(operation, target.work_item)
        if branch is None:
            raise MandorError(
                ErrorCode.PUBLISH_POLICY_BLOCKED,
                "outside a workflow there is no work to push; name a branch that is on GitHub "
                "already with --branch",
            )
        if operation is None:
            # Otherwise publishing refuses it, and records that.
            require_other_branch(branch, repository)
        item = NewPullRequest(
            title=title,
            body=body,
            head=branch,
            base=repository.default_branch,
            closes=closes,
            is_draft=is_draft,
        )

        async def push() -> None:
            if operation:
                await self._operation_publish.publish(
                    operation.operation_id,
                    title,
                    caller,
                    branch=branch,
                    identity=place.identity,
                    in_workflow=True,
                )

        action = await self._create(item, target, place, caller, push)
        if reviewers:
            await self.request_review(action.number or 0, reviewers, place, caller)
        return action

    async def requested_changes(self, number: int, place: Place) -> Review:
        """Return what the newest review of a pull request asks for."""
        target = await self._target(place)
        repository = target.repository.spec.external_ref
        review = await target.host.requested_changes(repository, number, place.identity)
        if review is None:
            raise MandorError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"nobody with a say in {repository} asks for changes in pull request {number}",
            )
        return review

    async def request_review(
        self, number: int, reviewers: tuple[str, ...], place: Place, caller: Caller
    ) -> None:
        """Ask named people to review a pull request and record the request."""
        await self.create(ReviewRequest(number=number, reviewers=reviewers), place, caller)

    async def submit_review(
        self, number: int, review: ReviewSubmission, place: Place, caller: Caller
    ) -> ExternalAction:
        return await self.create(NewReview(number=number, review=review), place, caller)

    async def status_comment(
        self,
        operation: Operation,
        external_ref: str,
        body: str,
        caller: Caller,
    ) -> Created:
        """Update the same comment even after the workflow has stopped running."""
        place = Place(project=operation.project, repository=operation.repository)
        target = replace(
            await self._target(place), operation=operation, policy="project status comments enabled"
        )
        number = external_ref.rpartition("#")[2]
        if not number.isdecimal():
            raise MandorError(ErrorCode.RESOURCE_NOT_FOUND, "the work item has no GitHub number")
        repo = target.repository
        item = NewComment(number=int(number), body=body)
        key = action_key(operation.operation_id, repo.repository_id, item)
        request = CreateRequest(
            repository_ref=repo.spec.external_ref, item=item, marker=key, identity=None
        )
        actor = await target.host.actor(request)
        action = ExternalAction(
            key=key,
            operation_id=operation.operation_id,
            actor=actor,
            kind=kind_of(item),
            repository_id=repo.repository_id,
            started_at=self._clock.now(),
        )
        await self._store(action, "status comment", target, caller)
        sending = target.host.status_comment(
            repo.spec.external_ref, int(number), operation.operation_id, body, None
        )
        sent = await self._or_record(sending, action, "status comment", target, caller)
        await self._store(
            replace(action, state=ActionState.SUCCEEDED, number=sent.number, url=sent.url),
            sent.url,
            target,
            caller,
        )
        return sent

    async def log_in(self, provider: str, show: Callable[[str, str], None], caller: Caller) -> str:
        """Let the operator allow mandor to act as them, and return who that is there."""
        actor = await self._hosts[provider].log_in(show)
        await self._record_login("log_in", caller, actor)
        return actor

    async def log_out(self, provider: str, caller: Caller) -> bool:
        was_there = await self._hosts[provider].log_out()
        if was_there:
            await self._record_login("log_out", caller)
        return was_there

    async def _target(self, place: Place) -> _Target:
        async with self._unit_of_work() as uow:
            projects = {project.name: project for project in await uow.projects.list()}
            operation = work_item = None
            if place.operation_id:
                operation = await uow.operations.find(place.operation_id)
                if operation is None:
                    raise operation_not_found(place.operation_id)
                if operation.work_item_id:
                    work_item = await uow.work_items.find(operation.work_item_id)
        name, repository = place.project, place.repository
        if operation:
            if operation.state is not OperationState.RUNNING:
                # Such as one that was cancelled while a step still works.
                raise MandorError(
                    ErrorCode.PUBLISH_POLICY_BLOCKED,
                    f"operation {operation.operation_id} is {operation.state}, so its workflow "
                    "can no longer act for it",
                    details={"operation": operation.operation_id, "state": str(operation.state)},
                )
            name, repository = operation.project, operation.repository
        if name is None:
            raise MandorError(
                ErrorCode.PROJECT_CONTEXT_REQUIRED,
                "outside a workflow, name the project with --project",
                details={"projects": sorted(projects)},
            )
        project = resolve_project(name, None, projects)
        binding = resolve_repository(repository, project)
        host = self._hosts.get(binding.spec.provider)
        if host is None:
            raise MandorError(
                ErrorCode.ACTOR_NOT_AVAILABLE,
                f"no plugin can act on {binding.spec.provider}, where {binding.spec.name} is",
            )
        policy = "asked for by an operator"
        if operation:
            policy = "a step of its workflow asked for it"
        elif place.once_for:
            policy = "mandor tells why it does nothing"
        return _Target(
            project=project,
            repository=binding,
            operation=operation,
            work_item=work_item,
            host=host,
            policy=policy,
        )

    async def _create(
        self,
        item: NewItem,
        target: _Target,
        place: Place,
        caller: Caller,
        prepare: Callable[[], Awaitable[None]] | None = None,
    ) -> ExternalAction:
        """Make the item, unless an earlier attempt did.

        `prepare` runs in any case, but only once it is certain that this identity may go on. So
        nothing is pushed for a pull request that nobody can open.
        """
        operation, repository = target.operation, target.repository
        key, earlier = self._ids.new(IdPrefix.ACTION), None
        asker = place.operation_id or place.once_for
        if asker:
            key = action_key(asker, repository.repository_id, item)
            async with self._unit_of_work() as uow:
                earlier = await uow.actions.find(key)
        request = CreateRequest(
            repository_ref=repository.spec.external_ref,
            item=item,
            marker=key,
            identity=place.identity,
        )
        action = ExternalAction(
            key=key,
            operation_id=operation.operation_id if operation else None,
            kind=kind_of(item),
            repository_id=repository.repository_id,
            started_at=earlier.started_at if earlier else self._clock.now(),
        )
        subject = _describe(item)
        is_done = earlier is not None and earlier.state is ActionState.SUCCEEDED
        if not is_done:
            actor = target.host.actor(request)
            action = replace(
                action, actor=await self._or_record(actor, action, subject, target, caller)
            )
        if prepare:
            await prepare()
        if earlier and is_done:
            return earlier
        await self._store(action, subject, target, caller)
        asking = self._ask(target.host, request, action, is_first=earlier is None)
        created, was_there = await self._or_record(asking, action, subject, target, caller)
        action = replace(
            action, state=ActionState.SUCCEEDED, number=created.number, url=created.url
        )
        summary = f"{created.url}, which was open already" if was_there else created.url
        pull = item if isinstance(item, NewPullRequest | NewIssue) else None
        await self._store(action, summary, target, caller, made=pull and (pull, created))
        return action

    async def _ask(
        self, host: CodeHost, request: CreateRequest, action: ExternalAction, *, is_first: bool
    ) -> tuple[Created, bool]:
        """Ask until it is there. Also tells whether it was before anybody asked.

        After a broken connection, nobody knows whether the item was made, so look first.
        """
        # shortcut: two processes that ask for the same at the same moment could both make it;
        # let the stored action name the process that works on it once steps run side by side.
        attempt = 0
        # There can only be one pull request for a branch, whoever opened it.
        look = not is_first or isinstance(request.item, NewPullRequest)
        while True:
            try:
                if look and (found := await host.find(request, action.started_at)):
                    return found, is_first and attempt == 0
                return await host.create(request), False
            except MandorError as error:
                is_brief = error.retryable and "retry_at" not in error.details
                if not is_brief or attempt == len(_PAUSES):
                    raise
            await asyncio.sleep(_PAUSES[attempt])
            attempt, look = attempt + 1, True

    async def _or_record[Answer](
        self,
        work: Awaitable[Answer],
        action: ExternalAction,
        subject: str,
        target: _Target,
        caller: Caller,
    ) -> Answer:
        """Wait for a code host, and store why it refused."""
        try:
            return await work
        except MandorError as error:
            action = replace(action, state=ActionState.FAILED)
            await self._store(action, subject, target, caller, error.code)
            raise

    async def _store(
        self,
        action: ExternalAction,
        summary: str,
        target: _Target,
        caller: Caller,
        error: ErrorCode | None = None,
        made: tuple[NewPullRequest | NewIssue, Created] | None = None,
    ) -> None:
        operation = target.operation
        async with self._unit_of_work() as uow:
            await uow.actions.save(action)
            if operation and made:
                await self._link(uow, target.project, operation, *made)
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command=f"create_{action.kind}",
                    result=action.state,
                    correlation_id=caller.correlation_id,
                    # Without an operation, it is found by the key that is hidden in its text.
                    operation_id=action.operation_id or action.key,
                    agent=operation.agent if operation else None,
                    runner=self._runner.name if operation else None,
                    project=target.project.name,
                    repository=target.repository.spec.name,
                    effective_actor=action.actor,
                    input_reference=action.key,
                    input_summary=summary,
                    policy_decision=target.policy,
                    error=error,
                )
            )
            await uow.commit()

    async def _link(
        self,
        uow: UnitOfWork,
        project: Project,
        operation: Operation,
        pull: NewPullRequest | NewIssue,
        created: Created,
    ) -> None:
        """Let events of a pull request lead back to the work it came from, and to its worktree."""
        provider = project.repository(operation.repository).provider
        known = await uow.work_items.find_by_ref(project.project_id, provider, created.ref)
        if isinstance(pull, NewIssue):
            if pull.parent and not known:
                await uow.work_items.save(
                    WorkItem(
                        work_item_id=self._ids.new(IdPrefix.WORK_ITEM),
                        project_id=project.project_id,
                        provider=provider,
                        external_ref=created.ref,
                        title=pull.title,
                        url=created.url,
                    )
                )
            return
        if operation.work_item_id:
            item = await uow.work_items.find(operation.work_item_id)
            if item and known is None:
                await uow.work_items.add_reference(item, created.ref)
            return
        item = known or WorkItem(
            work_item_id=self._ids.new(IdPrefix.WORK_ITEM),
            project_id=project.project_id,
            provider=provider,
            external_ref=created.ref,
            title=pull.title,
            url=created.url,
        )
        await uow.work_items.save(replace(item, branch=pull.head))
        await uow.operations.assign(operation.operation_id, item.work_item_id)
        worktree = await uow.worktrees.of_operation(operation.operation_id)
        if worktree and await uow.worktrees.of_work_item(item.work_item_id) is None:
            await uow.worktrees.save(replace(worktree, work_item_id=item.work_item_id))

    async def _record_login(self, command: str, caller: Caller, actor: str | None = None) -> None:
        async with self._unit_of_work() as uow:
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command=command,
                    result="succeeded",
                    correlation_id=caller.correlation_id,
                    effective_actor=actor,
                    policy_decision="asked for by an operator",
                )
            )
            await uow.commit()


def _describe(item: NewItem) -> str:
    """Tell what is about to be made. A title or a text can hold anything, so leave them out."""
    if isinstance(item, RiskLabel):
        return f"risk:{item.level} on pull request {item.number}"
    if isinstance(item, NewReview | ReviewRequest):
        return f"{kind_of(item)} on pull request {item.number}"
    if isinstance(item, NewIssue):
        return "a new issue"
    if isinstance(item, NewComment):
        return f"a comment on {item.number}"
    return f"a pull request from {item.head} into {item.base}"
