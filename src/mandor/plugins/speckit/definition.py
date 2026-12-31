"""What mandor has to know about a Spec Kit workflow. Spec Kit checks the rest itself."""

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, cast

from mandor.sdk import EngineWorkflow, ErrorCode, MandorError, WorkflowStep, parse_mapping

PROMPT_INPUT = "mandor_prompt"
APPROVE = "approve"
MINIMUM_VERSION = (1, 4, 5)
MISSING = "specify was not found; run `uv tool install specify-cli`"

_REPEATED = ("while", "do-while", "fan-out")


def check_version(output: str) -> None:
    """Refuse the output of `specify --version` when mandor cannot work with that version."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", output)
    if not match or tuple(map(int, match.groups())) < MINIMUM_VERSION:
        needed = ".".join(map(str, MINIMUM_VERSION))
        raise MandorError(
            ErrorCode.WORKFLOW_VERSION_UNSUPPORTED,
            f"{output.strip()[:80] or 'specify'} is too old; mandor needs {needed} or newer, "
            "run `uv tool upgrade specify-cli`",
        )


def load_workflow(path: Path) -> EngineWorkflow:
    def invalid(reason: str) -> MandorError:
        return MandorError(
            ErrorCode.WORKFLOW_INVALID, f"{path}: {reason}", details={"file": str(path)}
        )

    try:
        text = path.read_bytes().decode().replace("\r\n", "\n")
    except OSError as error:
        raise invalid(f"cannot read the file: {error.strerror}") from error
    except UnicodeDecodeError:
        raise invalid("not valid UTF-8") from None
    content = parse_mapping(text, invalid)
    problems = problems_of(content)
    if problems:
        raise invalid("invalid definition" + "".join(f"\n  {problem}" for problem in problems))
    return EngineWorkflow(
        name=path.parent.name,
        definition=text,
        steps=tuple(steps_of(content)),
        warnings=tuple(f"{path}: {warning}" for warning in warnings_of(content)),
    )


def failed(message: str) -> MandorError:
    return MandorError(ErrorCode.RUNNER_EXECUTION_FAILED, message)


def steps_of(content: Mapping[Any, Any]) -> list[WorkflowStep]:
    default = _mapping(content.get("workflow")).get("integration")
    return [
        WorkflowStep(
            name=str(step.get("id")),
            type=_type(step),
            depth=depth,
            agent=_text(step.get("integration") or default),
            verdict_input=_text(step.get("verdict_input")),
        )
        for step, depth, _ in _walk(content.get("steps"))
    ]


def captured_steps(content: Mapping[Any, Any]) -> list[str]:
    """Name the steps whose output Spec Kit keeps in the run instead of printing it."""
    return [
        str(step.get("id"))
        for step, _, _ in _walk(content.get("steps"))
        if step.get("capture") is True
    ]


def problems_of(content: Mapping[Any, Any]) -> list[str]:
    """Find what would let a run escape the control of mandor."""
    inputs = _mapping(content.get("inputs"))
    problems: list[str] = []
    if not _is_string_input(inputs.get(PROMPT_INPUT)):
        problems.append(f"inputs: {PROMPT_INPUT} must be declared with type string")
    asked: set[str] = set()
    for step, _, repeated in _walk(content.get("steps")):
        name = f"step {step.get('id')}"
        if _type(step) == "workflow":
            # Its gates and steps would have to be checked and kept from the agents as well.
            problems.append(f"{name}: calling another workflow is not supported yet")
        if _type(step) != "gate":
            continue
        options = _items(step.get("options", ["approve", "reject"]))
        if APPROVE not in [str(option).lower() for option in options]:
            problems.append(f"{name}: options must include {APPROVE}")
        verdict = step.get("verdict_input")
        if not isinstance(verdict, str) or verdict == PROMPT_INPUT:
            problems.append(f"{name}: needs a verdict_input, or mandor cannot pass on a decision")
            continue
        entry = inputs.get(verdict)
        if (
            entry is None
            or not _is_string_input(entry)
            or entry.get("required")
            or entry.get("default")
        ):
            problems.append(
                f"{name}: input {verdict} must be declared with type string, not required, "
                "and without a default"
            )
        # Spec Kit keeps the answer in the input, so whatever asks there next is let through.
        if verdict in asked:
            problems.append(f"{name}: another gate already uses verdict_input {verdict}")
        if repeated:
            problems.append(f"{name}: a gate in a loop would only be asked the first time")
        asked.add(verdict)
    return problems


def warnings_of(content: Mapping[Any, Any]) -> list[str]:
    return [
        f"step {step.get('id')}: has no timeout, so Spec Kit stops it after 300 seconds"
        for step, _, _ in _walk(content.get("steps"))
        if "timeout" not in step
        and (_type(step) == "prompt" or "mandor agent run" in str(step.get("run")))
    ]


def _walk(
    steps: object, depth: int = 0, repeated: bool = False
) -> Iterator[tuple[dict[Any, Any], int, bool]]:
    """Visit every step, in branches and loops too, with its depth and whether it may repeat."""
    for item in _items(steps):
        step = _mapping(item)
        if not step:
            continue
        yield step, depth, repeated
        nested = [step.get(key) for key in ("then", "else", "steps", "default")]
        nested += _mapping(step.get("cases")).values()
        nested.append([step.get("step")])
        for inner in nested:
            yield from _walk(inner, depth + 1, repeated or _type(step) in _REPEATED)


def _type(step: Mapping[Any, Any]) -> str:
    return str(step.get("type", "command"))


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _is_string_input(entry: object) -> bool:
    return _mapping(entry).get("type") == "string"


def _mapping(value: object) -> dict[Any, Any]:
    return cast(dict[Any, Any], value) if isinstance(value, dict) else {}


def _items(value: object) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []
