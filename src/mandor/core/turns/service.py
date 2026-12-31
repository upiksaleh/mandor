import asyncio
import json
from asyncio import Event
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.digest import digest
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import Operation, OperationState, operation_not_found
from mandor.core.operations.start import render_prompt
from mandor.core.projects.model import Project
from mandor.core.turns.answers import read_answer
from mandor.core.turns.model import AgentSession, Turn
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.core.workflows.model import (
    AnswerSchema,
    DefinitionLoader,
    Definitions,
    TurnProfile,
)
from mandor.core.workflows.prompts import read_inputs
from mandor.sdk.agent_client import AgentAnswer, AgentClient, AgentTurn, TokenUsage
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.runner import Halted, ProcessIdentity, Runner, RunRequest, Worktree

_MINUTE = 60
_ATTEMPTS = 2
"""How often an agent may answer in the wrong form."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AskAgent:
    """What a step of a workflow wants from an agent."""

    operation_id: str
    profile: str
    text: str | None = None
    """The prompt itself, unless it is made from a `prompt`."""
    prompt: str | None = None
    """The name of a template."""
    inputs: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class ReviewAgents:
    """Ask several reviewer profiles about the same worktree."""

    operation_id: str
    profiles: tuple[str, ...]
    need: str
    text: str


class _SessionLost(Exception):
    """The agent no longer knows the session it was to go on with."""


class TurnService:
    """Lets agents answer the steps of a workflow, in the worktree of its operation.

    Never keeps a transaction open while an agent works.
    """

    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        definitions: DefinitionLoader,
        clients: Mapping[str, AgentClient],
        runner: Runner,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._definitions = definitions
        self._clients = clients
        self._runner = runner
        self._clock = clock
        self._ids = ids

    async def ask(self, command: AskAgent, caller: Caller, halt: Event) -> str:
        """Return the final answer of an agent, checked against the form its profile names."""
        async with self._unit_of_work() as uow:
            operation = await uow.operations.find(command.operation_id)
            if operation is None:
                raise operation_not_found(command.operation_id)
            _require_running(operation)
            project = await uow.projects.find(operation.project)
            stored = await uow.worktrees.of_operation(operation.operation_id)
        if project is None or stored is None:
            raise LookupError(f"{operation.operation_id} has no worktree or project")
        definitions = await self._definitions()
        profile = definitions.turn_profile(command.profile)
        prompt = await self._prompt(command, profile, operation, project, definitions)
        repository = project.repository(operation.repository)
        schema = definitions.schemas[profile.output] if profile.output else None
        if schema and schema.name == "triage":
            async with self._unit_of_work() as uow:
                snapshot = await uow.snapshots.find(operation.operation_id)
            if not snapshot or not snapshot.may_start:
                raise MandorError(ErrorCode.WORKFLOW_INVALID, "triage needs may_start choices")
            choices = {
                "workflow": snapshot.may_start,
                "labels": snapshot.labels,
                "reviewers": snapshot.reviewers,
            }
            content = json.loads(json.dumps(schema.content))
            props = content["properties"]
            props["workflow"]["enum"] = snapshot.may_start
            for key in ("labels", "reviewers"):
                props[key]["items"]["enum"] = choices[key]
            schema = replace(schema, content=content)
            options = json.dumps(choices, sort_keys=True)
            profile = replace(profile, digest=digest((profile.digest + options).encode()))
            prompt = f"Allowed choices (use an empty list if none): {options}\n\n{prompt}"
        conversation = _Conversation(
            operation=operation,
            profile=profile,
            schema=schema,
            worktree_id=stored.worktree_id,
            worktree=self._runner.worktree(operation.operation_id, stored.place, repository),
        )
        try:
            answer = await self._answer(conversation, prompt, halt)
        except MandorError as error:
            if error.details.get("quota"):
                waiting = profile.on_limit == "wait"
                error = MandorError(
                    ErrorCode.RUNNER_UNAVAILABLE,
                    error.message,
                    details={**error.details, "wait_for_quota": waiting},
                    retryable=waiting,
                    correlation_id=error.correlation_id,
                )
            await self._record(conversation, prompt, caller, error.code)
            raise
        await self._record(conversation, prompt, caller)
        conversation.worktree.note(f"answer of {profile.name}", answer)
        return answer

    async def review(self, command: ReviewAgents, caller: Caller, halt: Event) -> str:
        """Run reviewers side by side and combine their verdicts without letting them edit files."""
        required = _needed(command.need, len(command.profiles))
        schema = (await self._definitions()).schemas["review"]
        worktree = await self._worktree_for(command.operation_id)
        before = await self._status(worktree, halt)
        found = await asyncio.gather(
            *(
                self.ask(
                    AskAgent(
                        operation_id=command.operation_id,
                        profile=profile,
                        text=command.text,
                        inputs={},
                    ),
                    caller,
                    halt,
                )
                for profile in command.profiles
            ),
            return_exceptions=True,
        )
        after = await self._status(worktree, halt)
        if before != after:
            changed = sorted(
                name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
            )
            raise MandorError(
                ErrorCode.RUNNER_EXECUTION_FAILED,
                "reviewer changed the worktree: " + ", ".join(changed),
            )
        summaries: list[str] = []
        findings: list[dict[str, object]] = []
        approvals = 0
        for profile, result in zip(command.profiles, found, strict=True):
            if isinstance(result, MandorError):
                summaries.append(f"reviewer failed: {profile}: {result.code}")
                continue
            if isinstance(result, BaseException):
                raise result
            raw, problems = read_answer(result, schema.content)
            if problems:
                summaries.append(f"reviewer failed: {profile}: invalid review")
                continue
            answer = cast(dict[str, Any], raw)
            approvals += answer["verdict"] == "approve"
            summaries.append(f"{profile}: {answer['summary']}")
            for item in answer["findings"]:
                findings.append({**item, "text": f"[{profile}] {item['text']}"})
        verdict = "approve" if approvals >= required else "request_changes"
        return json.dumps(
            {"verdict": verdict, "summary": "\n".join(summaries), "findings": findings},
            ensure_ascii=False,
        )

    async def _worktree_for(self, operation_id: str) -> Worktree:
        async with self._unit_of_work() as uow:
            operation = await uow.operations.find(operation_id)
            if operation is None:
                raise operation_not_found(operation_id)
            _require_running(operation)
            project = await uow.projects.find(operation.project)
            stored = await uow.worktrees.of_operation(operation_id)
        if project is None or stored is None:
            raise LookupError(f"{operation_id} has no worktree or project")
        return self._runner.worktree(
            operation_id, stored.place, project.repository(operation.repository)
        )

    @staticmethod
    async def _status(worktree: Worktree, halt: Event) -> dict[str, str]:
        async def git(*args: str) -> str:
            code, output, errors = await worktree.git(*args, timeout_seconds=30, halt=halt)
            # A difference is the expected result of comparing an untracked file with /dev/null.
            if code and not (code == 1 and "--no-index" in args):
                raise MandorError(
                    ErrorCode.RUNNER_EXECUTION_FAILED, errors.strip() or "cannot read worktree"
                )
            return output

        status = await git(
            "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all"
        )
        files = {"HEAD": await git("rev-parse", "HEAD")}
        for entry in status.split("\0"):
            if not entry:
                continue
            name = entry[3:]
            base = ("--no-index", "--", "/dev/null") if entry.startswith("??") else ("HEAD", "--")
            diff = await git("diff", "--binary", "--no-ext-diff", "--no-textconv", *base, name)
            files[name] = digest((entry + diff).encode())
        return files

    async def _prompt(
        self,
        command: AskAgent,
        profile: TurnProfile,
        operation: Operation,
        project: Project,
        definitions: Definitions,
    ) -> str:
        text = command.text
        if command.prompt is not None:
            template = definitions.prompt(command.prompt)
            async with self._unit_of_work() as uow:
                resources = await uow.resources.list()
            text = render_prompt(
                template,
                operation,
                project,
                agent=profile.name,
                role=project.role_of(operation.agent) or "",
                inputs=read_inputs(template.inputs, command.inputs),
                known=definitions.resources,
                resources=resources,
            )
        if not text or not text.strip():
            raise MandorError(ErrorCode.PROMPT_CONTEXT_INCOMPLETE, "the prompt is empty")
        return f"{profile.instructions.rstrip()}\n\n{text}" if profile.instructions else text

    async def _answer(self, conversation: "_Conversation", prompt: str, halt: Event) -> str:
        schema, correction = conversation.schema, None
        problems: list[str] = []
        for _ in range(_ATTEMPTS):
            try:
                answer = await self._ask(conversation, prompt, correction, halt)
            except _SessionLost:
                conversation.session = None
                answer = await self._ask(conversation, prompt, correction, halt)
            if schema is None:
                return answer.text
            value, problems = read_answer(answer.text, schema.content)
            if not problems:
                # On one line, so that whoever reads it needs to know no more than JSON.
                return json.dumps(value, ensure_ascii=False)
            correction = _again(problems, schema)
        raise MandorError(
            ErrorCode.RUNNER_EXECUTION_FAILED,
            f"agent {conversation.profile.name} did not answer in the form "
            f"{conversation.profile.output}: {'; '.join(problems)}",
        )

    async def _ask(
        self, conversation: "_Conversation", prompt: str, correction: str | None, halt: Event
    ) -> AgentAnswer:
        """Let the agent work once, and store how that went.

        `correction` tells what was wrong with its last answer, if there was one.
        """
        profile, schema = conversation.profile, conversation.schema
        client = self._clients[profile.client]
        turn = await self._begin(conversation)
        question = prompt
        if correction:
            question = f"{prompt}\n\n{correction}" if turn.is_new_session else correction

        async def save(**changes: object) -> None:
            conversation.turns[-1] = replace(conversation.turns[-1], **changes)  # pyright: ignore[reportArgumentType]
            async with self._unit_of_work() as uow:
                await self._store(uow, conversation)
                await uow.commit()

        async def on_start(process: ProcessIdentity) -> None:
            await save(process=process)

        async def on_line(line: str) -> None:
            session = client.session_in(line)
            if session and session != conversation.turns[-1].session:
                await save(session=session)

        command = client.command(
            AgentTurn(
                settings=profile.settings,
                schema=schema.path if schema else None,
                session=turn.session,
                is_new=turn.is_new_session,
            )
        )
        request = RunRequest(
            label=f"agent {profile.name}",
            command=command,
            env=profile.env,
            stdin=question,
            timeout_seconds=profile.timeout_minutes * _MINUTE,
        )
        try:
            code, output = await conversation.worktree.capture(request, on_start, halt, on_line)
            if code == 1 and not output.strip() and not turn.is_new_session:
                await save(finished_at=self._clock.now(), error=ErrorCode.RESOURCE_NOT_FOUND)
                raise _SessionLost
            answer = client.read(code, output)
        except FileNotFoundError:
            await save(finished_at=self._clock.now(), error=ErrorCode.RUNNER_UNAVAILABLE)
            raise MandorError(
                ErrorCode.RUNNER_UNAVAILABLE,
                f"agent {profile.name}: command {command[0]} was not found; install it, or "
                "correct the profile",
            ) from None
        except Halted:
            await save(finished_at=self._clock.now(), error=ErrorCode.RUNNER_UNAVAILABLE)
            raise MandorError(
                ErrorCode.RUNNER_UNAVAILABLE,
                f"agent {profile.name} was stopped before it finished",
                retryable=True,
            ) from None
        except MandorError as error:
            await save(finished_at=self._clock.now(), error=error.code)
            raise
        usage, session = answer.usage, conversation.turns[-1].session
        if usage and answer.counts_session:
            async with self._unit_of_work() as uow:
                usage = _without(usage, await uow.turns.of_session(session))
        await save(finished_at=self._clock.now(), usage=usage)
        conversation.session = session if client.remembers else None
        return answer

    async def _begin(self, conversation: "_Conversation") -> Turn:
        """Store a turn before its agent starts, together with the choice of its session."""
        operation, profile = conversation.operation, conversation.profile
        async with self._unit_of_work() as uow:
            if not conversation.turns:
                conversation.session = await self._earlier_session(uow, conversation)
            turn = Turn(
                turn_id=self._ids.new(IdPrefix.TURN),
                operation_id=operation.operation_id,
                profile=profile.name,
                client=profile.client,
                session=conversation.session or self._ids.uuid(),
                is_new_session=conversation.session is None,
                started_at=self._clock.now(),
            )
            conversation.turns.append(turn)
            await self._store(uow, conversation)
            await uow.commit()
        return turn

    async def _earlier_session(self, uow: UnitOfWork, conversation: "_Conversation") -> str | None:
        """Return the session in which the agent still knows its work, if it may go on there."""
        profile, rule = conversation.profile, conversation.profile.session
        known = await uow.turns.find_session(conversation.worktree_id, profile.name)
        if rule is None or known is None or known.profile_digest != profile.digest:
            return None
        is_expired = self._clock.now() > known.last_used_at + rule.reuse_within
        if is_expired and not rule.resumes_expired:
            return None
        # Steps can run side by side, and a session only takes one question at a time. No agent
        # outlives the run of an operation, so what is older than this run has ended.
        run = (await uow.operations.events(conversation.operation.operation_id))[-1]
        others = await uow.turns.of_session(known.session)
        if any(o.finished_at is None and o.started_at >= run.occurred_at for o in others):
            return None
        return known.session

    async def _store(self, uow: UnitOfWork, conversation: "_Conversation") -> None:
        """Store the newest turn, and that its session can be continued from now on."""
        turn, profile = conversation.turns[-1], conversation.profile
        await uow.turns.save(turn)
        if profile.session:
            await uow.turns.save_session(
                AgentSession(
                    worktree_id=conversation.worktree_id,
                    profile=profile.name,
                    session=turn.session,
                    profile_digest=profile.digest,
                    last_used_at=self._clock.now(),
                )
            )

    async def _record(
        self,
        conversation: "_Conversation",
        prompt: str,
        caller: Caller,
        error: ErrorCode | None = None,
    ) -> None:
        operation, profile = conversation.operation, conversation.profile
        async with self._unit_of_work() as uow:
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command="run_agent",
                    result="failed" if error else "succeeded",
                    correlation_id=caller.correlation_id,
                    operation_id=operation.operation_id,
                    agent=profile.name,
                    runner=self._runner.name,
                    project=operation.project,
                    repository=operation.repository,
                    input_reference=digest(prompt.encode()),
                    input_summary=f"{profile.client}, turns: {len(conversation.turns)}",
                    policy_decision="a step of its workflow asked for it",
                    error=error,
                )
            )
            await uow.commit()


@dataclass(slots=True, kw_only=True)
class _Conversation:
    """What stays the same while an agent is asked, and the turns so far."""

    operation: Operation
    profile: TurnProfile
    schema: AnswerSchema | None
    worktree_id: str
    worktree: Worktree
    session: str | None = None
    """The one to go on with. Without it, the agent knows nothing of the turns before."""
    turns: list[Turn] = field(default_factory=list[Turn])


def _require_running(operation: Operation) -> None:
    if operation.state is not OperationState.RUNNING:
        # Such as one that was cancelled while a step still works.
        raise MandorError(
            ErrorCode.STATE_TRANSITION_INVALID,
            f"operation {operation.operation_id} is {operation.state}, so its workflow can no "
            "longer ask an agent",
            details={"operation": operation.operation_id, "state": str(operation.state)},
        )


def _again(problems: list[str], schema: AnswerSchema) -> str:
    listed = "\n".join(f"- {problem}" for problem in problems)
    return (
        f"Your answer does not have the form that a program needs to read it:\n{listed}\n\n"
        "Give the same answer again as JSON that fits this schema, and write nothing else:\n"
        f"{json.dumps(schema.content)}"
    )


def _without(total: TokenUsage, earlier: Sequence[Turn]) -> TokenUsage:
    """Take off what earlier turns of the same session used."""
    known = [turn.usage for turn in earlier if turn.usage]
    return TokenUsage(
        read=max(0, total.read - sum(usage.read for usage in known)),
        from_cache=max(0, total.from_cache - sum(usage.from_cache for usage in known)),
        written=max(0, total.written - sum(usage.written for usage in known)),
    )


def _needed(value: str, count: int) -> int:
    if value == "all":
        return count
    if value == "any":
        return 1
    try:
        needed = int(value)
    except ValueError:
        raise MandorError(
            ErrorCode.PROMPT_CONTEXT_INCOMPLETE, "--need must be all, any, or a number"
        ) from None
    if needed < 1 or needed > count:
        raise MandorError(
            ErrorCode.PROMPT_CONTEXT_INCOMPLETE, f"--need must be between 1 and {count}"
        )
    return needed
