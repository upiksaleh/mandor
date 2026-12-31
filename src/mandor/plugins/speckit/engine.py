import asyncio
import io
import json
import re
import tarfile
from asyncio import Event
from collections.abc import Awaitable, Callable, Collection, Mapping
from functools import partial
from pathlib import Path
from typing import Any, cast

import yaml

from mandor.plugins.speckit.definition import (
    APPROVE,
    MISSING,
    PROMPT_INPUT,
    captured_steps,
    check_version,
    failed,
    load_workflow,
    steps_of,
)
from mandor.sdk import (
    CONFIG_VARIABLE,
    OPERATION_VARIABLE,
    CheckResult,
    CheckStatus,
    EngineJob,
    EngineWorkflow,
    ErrorCode,
    Gate,
    MandorError,
    OnStart,
    PluginContext,
    Probe,
    RunRequest,
    StepOutput,
    Worktree,
)

_FOLDER = ".specify"
_WORKFLOWS = f"{_FOLDER}/workflows"
_RUNS = f"{_WORKFLOWS}/runs"
_FILE_SECONDS = 60
_COMMON_FOLDER = ("--path-format=absolute", "--git-common-dir")
_STATE_LIMIT = 50_000_000
_SHOWN_LINES = 20
# The files belong to the user agents run as, so these small scripts do all work on them.
_HIDE = """\
exec 2>&1
grep -qxF "$2" "$1" 2>/dev/null && exit 0
mkdir -p "$(dirname "$1")"
[ -z "$(tail -c 1 "$1" 2>/dev/null)" ] || echo >>"$1"
echo "$2" >>"$1"
"""
_REMOVE_LINKS = """\
exec 2>&1
for folder; do [ ! -L "$folder" ] || rm "$folder"; done
"""
# Other operations may have worked here. Of their runs the state stays, which is only read.
_KEEP_STATES = """\
exec 2>&1
[ -e "$1" ] || exit 0
find "$1" ! -type d ! -name state.json -exec rm -f -- {} +
rm -rf -- "$1/$2" "$1/$2"-*
"""
_UNPACK = """\
exec 2>&1
mkdir -p "$1" && tar -xf - -C "$1"
"""
_READ = f"""\
[ -f "$1" ] && [ ! -L "$1" ] && head -c {_STATE_LIMIT} "$1"
"""
_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class SpecKitWorkflowEngine:
    """Runs a workflow with several steps through the `specify` command, in the worktree.

    Spec Kit itself runs outside the sandbox of the agents, and it executes what it finds in
    `.specify/workflows`, a folder the agents can write to. So that folder is put in order
    before every start, and `specify` is never started just to look something up.
    """

    def __init__(self, context: PluginContext) -> None:
        self._config_path = context.config_path
        self._project_path = context.project_path

    def load(self, workflow: str | None) -> EngineWorkflow:
        if not _NAME.fullmatch(workflow or ""):
            raise ValueError("engine speckit needs the ID of a workflow in .specify/workflows")
        return load_workflow(self._project_path / _WORKFLOWS / str(workflow) / "workflow.yml")

    def check(self, probe: Probe) -> CheckResult:
        code, output = probe(("specify", "--version"))
        if code != 0:
            return CheckResult("spec kit", CheckStatus.WARN, MISSING)
        try:
            check_version(output)
        except MandorError as error:
            return CheckResult("spec kit", CheckStatus.WARN, error.message)
        return CheckResult("spec kit", CheckStatus.OK, output)

    async def run(
        self,
        job: EngineJob,
        on_run: Callable[[str], Awaitable[None]],
        on_start: OnStart,
        halt: Event,
    ) -> Gate | None:
        await self._require_version(job, halt)
        state = await _read_state(job.worktree, job.run_id, halt) if job.run_id else None
        status = state["status"] if state else None
        if status == "completed":
            return None
        if job.run_id and state and status in ("failed", "paused"):
            await self._place(job, _WORKFLOWS, halt)
            await _restore_run(job, state, halt)
            command = ["resume", job.run_id]
            if job.approved_step:
                command += ["--input", f"{_verdict_input(job)}={APPROVE}"]
            return await self._specify(job, job.run_id, command, on_start, halt)
        # Spec Kit refuses to continue a run that was killed, so its steps start over.
        run_id = _next_run(job)
        await self._place(job, _WORKFLOWS if job.run_id else _FOLDER, halt)
        file = await self._write_definition(job, halt)
        await on_run(run_id)
        command = ["run", str(file), "--input", f"{PROMPT_INPUT}={job.prompt}"]
        return await self._specify(job, run_id, command, on_start, halt)

    async def current_step(self, worktree: Worktree, run_id: str) -> str | None:
        state = await _read_state(worktree, run_id, Event())
        if state is None or state["status"] == "completed":
            return None
        step = state.get("current_step_id")
        return step if isinstance(step, str) else None

    async def step_outputs(
        self, worktree: Worktree, run_id: str, definition: str | None
    ) -> tuple[StepOutput, ...]:
        captured = captured_steps(yaml.safe_load(definition)) if definition else []
        state = await _read_state(worktree, run_id, Event()) if captured else None
        results = _mapping((state or {}).get("step_results"))
        found: list[StepOutput] = []
        for step in captured:
            # In a loop, the newest result has the plain name. A fan-out only has `<id>:<step>:<n>`.
            repeated = [name for name in results if name.split(":")[-2:-1] == [step]]
            for name in [step] if step in results else repeated:
                output = _mapping(_mapping(results[name]).get("output"))
                text = output.get("stdout")
                if isinstance(text, str):
                    is_cut = output.get("stdout_truncated") is True
                    found.append(StepOutput(step=name, text=text, is_cut=is_cut))
        return tuple(found)

    async def _require_version(self, job: EngineJob, halt: Event) -> None:
        request = RunRequest(
            label="version check",
            command=("specify", "--version"),
            env=job.env,
            stdin="",
            timeout_seconds=60,
        )
        try:
            _, output = await job.worktree.capture(request, None, halt)
        except FileNotFoundError:
            raise MandorError(ErrorCode.RUNNER_UNAVAILABLE, MISSING, retryable=True) from None
        check_version(output)

    async def _place(self, job: EngineJob, folder: str, halt: Event) -> None:
        """Copy a folder of the project to the worktree, except for files the repository tracks."""
        git, worktree = partial(_git, job, halt), job.worktree
        excluded = f"{await git('rev-parse', *_COMMON_FOLDER)}/info/exclude"
        await _work_on_files(worktree, halt, _HIDE, excluded, f"{_FOLDER}/")
        if await git("diff", "--name-only", "--no-ext-diff", job.base_commit, "--", _WORKFLOWS):
            raise failed(
                f"{_WORKFLOWS} of the repository was changed, and Spec Kit would run it outside "
                f"the sandbox of the agents; restore it in {worktree.path}, then resume"
            )
        await _work_on_files(worktree, halt, _REMOVE_LINKS, _FOLDER, _WORKFLOWS)
        await git("clean", "-ffdxq", f"--exclude=/{_RUNS}", "--", _WORKFLOWS)
        await _work_on_files(worktree, halt, _KEEP_STATES, _RUNS, job.operation_id)
        tracked = await git("ls-files", "-z", "--", _FOLDER)
        kept = {*tracked.split("\0"), _RUNS}
        files = await _pack({}, self._project_path, folder, kept)
        await _work_on_files(worktree, halt, _UNPACK, ".", stdin=files)

    async def _write_definition(self, job: EngineJob, halt: Event) -> Path:
        """Write the stored definition where no agent can change it, next to its own files."""
        name, definition = _workflow(job)
        files = await _pack({"workflow.yml": definition}, self._project_path / _WORKFLOWS / name)
        folder = job.worktree.side_path
        await _work_on_files(job.worktree, halt, _UNPACK, str(folder), stdin=files)
        return folder / "workflow.yml"

    async def _specify(
        self,
        job: EngineJob,
        run_id: str,
        command: list[str],
        on_start: OnStart,
        halt: Event,
    ) -> Gate | None:
        request = RunRequest(
            label="workflow",
            command=("specify", "workflow", *command, "--json"),
            env=(
                *job.env,
                f"SPECKIT_WORKFLOW_RUN_ID={run_id}",
                # Neither is a secret. They tell a step that runs mandor what it works for.
                f"{CONFIG_VARIABLE}={self._config_path}",
                f"{OPERATION_VARIABLE}={job.operation_id}",
            ),
            stdin="",
            timeout_seconds=job.timeout_seconds,
        )
        code, output = await job.worktree.capture(request, on_start, halt)
        name, _ = _workflow(job)
        try:
            result: dict[str, Any] = json.loads(output)
            status, step = result["status"], result.get("current_step_id")
        except (ValueError, KeyError, TypeError):
            raise failed(
                f"workflow {name} ended with exit code {code} before its first step"
            ) from None
        if status == "completed":
            return None
        gate = result.get("gate")
        if status == "paused" and gate:
            return Gate(run_id=run_id, step=gate["step_id"], message=gate["message"] or "")
        reason = str(result.get("error") or status).strip().splitlines()[:1]
        message = f"workflow {name} stopped at step {step}: {''.join(reason)}"
        state = await _read_state(job.worktree, run_id, halt)
        raise failed("\n  ".join((message, *_errors_of(state, step))))


async def _work_on_files(
    worktree: Worktree, halt: Event, script: str, *arguments: str, stdin: bytes = b""
) -> None:
    code, output = await _run_script(worktree, halt, script, *arguments, stdin=stdin)
    if code != 0:
        reason = "".join(output.strip().splitlines()[-1:]) or f"exit code {code}"
        raise failed(f"cannot prepare the files of Spec Kit: {reason}")


async def _run_script(
    worktree: Worktree, halt: Event, script: str, *arguments: str, stdin: bytes = b""
) -> tuple[int, str]:
    request = RunRequest(
        label="files",
        command=("sh", "-c", script, "sh", *arguments),
        env=(),
        stdin=stdin,
        timeout_seconds=_FILE_SECONDS,
        is_work=False,
    )
    return await worktree.capture(request, None, halt)


async def _pack(
    texts: Mapping[str, str],
    base: Path | None = None,
    folder: str = ".",
    skip: Collection[str] = (),
) -> bytes:
    """Pack the files in `texts`, on top of those in a folder below `base` when it exists."""

    def pack() -> bytes:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", dereference=True) as archive:
            if base and (base / folder).is_dir():
                archive.add(
                    base / folder, folder, filter=lambda file: None if file.name in skip else file
                )
            for name, text in texts.items():
                entry = tarfile.TarInfo(name)
                content = text.encode()
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
        return buffer.getvalue()

    try:
        return await asyncio.to_thread(pack)
    except OSError as error:
        raise failed(f"cannot read the files of Spec Kit: {error}") from error


def _workflow(job: EngineJob) -> tuple[str, str]:
    if job.workflow is None or job.definition is None:
        raise LookupError(f"{job.operation_id} was stored without the workflow of its engine")
    return job.workflow, job.definition


def _next_run(job: EngineJob) -> str:
    if job.run_id is None:
        return job.operation_id
    number = job.run_id.removeprefix(job.operation_id).removeprefix("-") or "1"
    return f"{job.operation_id}-{int(number) + 1}"


def _verdict_input(job: EngineJob) -> str:
    _, definition = _workflow(job)
    for step in steps_of(yaml.safe_load(definition)):
        if step.name == job.approved_step and step.verdict_input:
            return step.verdict_input
    raise LookupError(f"{job.operation_id} was approved at an unknown step")


async def _read_state(worktree: Worktree, run_id: str, halt: Event) -> dict[str, Any] | None:
    """Read what Spec Kit stored about a run. An agent may have put anything there instead."""
    try:
        _, output = await _run_script(worktree, halt, _READ, f"{_RUNS}/{run_id}/state.json")
        state: Any = json.loads(output)
    except (MandorError, ValueError, RecursionError):
        return None
    if not isinstance(state, dict):
        return None
    known = cast(dict[str, Any], state)
    return known if isinstance(known.get("status"), str) else None


def _errors_of(state: dict[str, Any] | None, step: object) -> list[str]:
    """Return the end of what a step wrote to standard error, which the log does not have."""
    result = _mapping(_mapping((state or {}).get("step_results")).get(str(step)))
    errors = _mapping(result.get("output")).get("stderr")
    return errors.strip().splitlines()[-_SHOWN_LINES:] if isinstance(errors, str) else []


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


async def _restore_run(job: EngineJob, state: dict[str, Any], halt: Event) -> None:
    # shortcut: the state itself is believed, so a process that outlived its agent could still
    # change it; keep a copy outside the worktree when agents turn out to leave such processes.
    folder = f"{_RUNS}/{job.run_id}"
    texts = {
        f"{folder}/state.json": json.dumps(state),
        f"{folder}/workflow.yml": _workflow(job)[1],
    }
    await _work_on_files(job.worktree, halt, _UNPACK, ".", stdin=await _pack(texts))


async def _git(job: EngineJob, halt: Event, *arguments: str) -> str:
    code, output, errors = await job.worktree.git(
        *arguments, timeout_seconds=_FILE_SECONDS, halt=halt
    )
    if code != 0:
        reason = "".join(errors.strip().splitlines()[-1:]) or f"exit code {code}"
        raise failed(f"repository {job.repository.name}: git {arguments[0]} failed: {reason}")
    return output.rstrip("\n")
