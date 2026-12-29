import asyncio
import json
import os
import shutil
import stat
from asyncio import Event
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import yaml

from mandor.adapters.runners.local import LocalRunner, failed
from mandor.adapters.workflow_engines.speckit_definition import (
    APPROVE,
    MISSING,
    PROMPT_INPUT,
    check_version,
    steps_of,
)
from mandor.application.ports.runner import ProcessIdentity, RunRequest
from mandor.application.ports.workflow_engine import EngineJob
from mandor.domain.approvals.model import Gate
from mandor.domain.common.errors import ErrorCode, MandorError

_FOLDER = ".specify"
_WORKFLOWS = f"{_FOLDER}/workflows"
_RUNS = f"{_WORKFLOWS}/runs"
_GIT_SECONDS = 60


class SpecKitWorkflowEngine:
    """Runs a workflow with several steps through the `specify` command, in the worktree.

    Spec Kit itself runs outside the sandbox of the agents, and it executes what it finds in
    `.specify/workflows`, a folder the agents can write to. So that folder is put in order
    before every start, and `specify` is never started just to look something up.
    """

    def __init__(self, runner: LocalRunner, data_path: Path, project_path: Path) -> None:
        self._runner = runner
        self._data_path = data_path
        self._project_path = project_path

    async def run(
        self,
        job: EngineJob,
        on_run: Callable[[str], Awaitable[None]],
        on_start: Callable[[ProcessIdentity], Awaitable[None]],
        halt: Event,
    ) -> Gate | None:
        await self._require_version(job, halt)
        worktree = self._runner.worktree(job.operation_id)
        state = await asyncio.to_thread(_read_state, worktree, job.run_id) if job.run_id else None
        status = state["status"] if state else None
        if status == "completed":
            return None
        if job.run_id and state and status in ("failed", "paused"):
            await self._place(job, worktree, _WORKFLOWS, halt)
            await _attempt(_restore_run, worktree, job, state)
            command = ["resume", job.run_id]
            if job.approved_step:
                command += ["--input", f"{_verdict_input(job)}={APPROVE}"]
            return await self._specify(job, job.run_id, command, on_start, halt)
        # Spec Kit refuses to continue a run that was killed, so its steps start over.
        run_id = _next_run(job)
        await self._place(job, worktree, _WORKFLOWS if job.run_id else _FOLDER, halt)
        file = await _attempt(self._write_definition, job)
        await on_run(run_id)
        command = ["run", str(file), "--input", f"{PROMPT_INPUT}={job.snapshot.prompt}"]
        return await self._specify(job, run_id, command, on_start, halt)

    async def current_step(self, operation_id: str, run_id: str) -> str | None:
        worktree = self._runner.worktree(operation_id)
        state = await asyncio.to_thread(_read_state, worktree, run_id)
        if state is None or state["status"] == "completed":
            return None
        step = state.get("current_step_id")
        return step if isinstance(step, str) else None

    async def _require_version(self, job: EngineJob, halt: Event) -> None:
        request = RunRequest(
            operation_id=job.operation_id,
            label="version check",
            command=("specify", "--version"),
            env=job.snapshot.env,
            stdin="",
            timeout_seconds=60,
        )
        try:
            _, output = await self._runner.run_captured(request, None, halt)
        except FileNotFoundError:
            raise MandorError(ErrorCode.RUNNER_UNAVAILABLE, MISSING, retryable=True) from None
        check_version(output)

    async def _place(self, job: EngineJob, worktree: Path, folder: str, halt: Event) -> None:
        """Copy a folder of the project to the worktree, except for files the repository tracks."""
        clone = self._runner.clone(job.repository, _GIT_SECONDS, halt)
        await clone.exclude(f"{_FOLDER}/")
        if await clone.differs(worktree, job.base_commit, _WORKFLOWS):
            raise failed(
                f"{_WORKFLOWS} of the repository was changed, and Spec Kit would run it outside "
                f"the sandbox of the agents; restore it in {worktree}, then resume"
            )
        await _attempt(_remove_links, worktree)
        await clone.clean(worktree, _WORKFLOWS)
        kept = {*await clone.tracked(worktree, _FOLDER), _RUNS}

        def ignore(source: str, names: list[str]) -> list[str]:
            inside = Path(source).relative_to(self._project_path)
            return [name for name in names if (inside / name).as_posix() in kept]

        def copy() -> None:
            source, target = self._project_path / folder, worktree / folder
            shutil.copytree(source, target, ignore=ignore, dirs_exist_ok=True)

        await _attempt(copy)

    def _write_definition(self, job: EngineJob) -> Path:
        """Write the stored definition where no agent can change it, next to its own files."""
        name, definition = _workflow(job)
        folder = self._data_path / "workflows" / job.operation_id
        source = self._project_path / _WORKFLOWS / name
        if source.is_dir():
            shutil.copytree(source, folder, dirs_exist_ok=True)
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / "workflow.yml"
        file.write_text(definition, encoding="utf-8")
        return file

    async def _specify(
        self,
        job: EngineJob,
        run_id: str,
        command: list[str],
        on_start: Callable[[ProcessIdentity], Awaitable[None]],
        halt: Event,
    ) -> Gate | None:
        request = RunRequest(
            operation_id=job.operation_id,
            label="workflow",
            command=("specify", "workflow", *command, "--json"),
            env=(*job.snapshot.env, f"SPECKIT_WORKFLOW_RUN_ID={run_id}"),
            stdin="",
            timeout_seconds=job.snapshot.timeout_minutes * 60,
        )
        code, output = await self._runner.run_captured(request, on_start, halt)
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
        raise failed(f"workflow {name} stopped at step {step}: {''.join(reason)}")


async def _attempt[**P, T](action: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Change files in a thread. A failure is one of the operation."""
    try:
        return await asyncio.to_thread(action, *args, **kwargs)
    except OSError as error:
        raise failed(f"cannot prepare the files of Spec Kit: {error}") from error


def _workflow(job: EngineJob) -> tuple[str, str]:
    name, definition = job.snapshot.engine_workflow, job.snapshot.engine_definition
    if name is None or definition is None:
        raise LookupError(f"{job.operation_id} was stored without the workflow of its engine")
    return name, definition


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


def _read_state(worktree: Path, run_id: str) -> dict[str, Any] | None:
    """Read what Spec Kit stored about a run. An agent may have put anything there instead."""
    path = worktree / _RUNS / run_id / "state.json"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with open(descriptor, "rb") as file:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            state = json.load(file)
    except (OSError, ValueError, RecursionError):
        return None
    return state if isinstance(state, dict) and isinstance(state.get("status"), str) else None


def _restore_run(worktree: Path, job: EngineJob, state: dict[str, Any]) -> None:
    # shortcut: the state itself is believed, so a process that outlived its agent could still
    # change it; keep a copy outside the worktree when agents turn out to leave such processes.
    folder = worktree / _RUNS / (job.run_id or "")
    folder.mkdir(parents=True)
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (folder / "workflow.yml").write_text(_workflow(job)[1], encoding="utf-8")


def _remove_links(worktree: Path) -> None:
    """Keep the copy inside the worktree."""
    for folder in (_FOLDER, _WORKFLOWS):
        if (worktree / folder).is_symlink():
            (worktree / folder).unlink()
