import json
import math
from collections.abc import Mapping, Sequence

from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.operations.snapshot import InputValue
from mandor.domain.workflows.model import InputField, InputType


def read_inputs(declared: Sequence[InputField], given: Mapping[str, str]) -> dict[str, InputValue]:
    """Convert each input to its declared type, or name every one that does not fit."""
    fields = {field.name: field for field in declared}
    problems = {name: "is not an input of this prompt" for name in given if name not in fields}
    values: dict[str, InputValue] = {}
    for name, field in fields.items():
        if name not in given:
            if field.required:
                problems[name] = "is required"
            continue
        value = _convert(field.type, given[name])
        if value is None:
            problems[name] = f"must be a {field.type}"
        else:
            values[name] = value
    if problems:
        raise MandorError(
            ErrorCode.PROMPT_CONTEXT_INCOMPLETE,
            "; ".join(f"input {name} {problem}" for name, problem in problems.items()),
            details={"fields": list(problems)},
        )
    return values


def _convert(expected: InputType, text: str) -> InputValue | None:
    if expected is InputType.STRING:
        return text
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if expected is InputType.BOOLEAN:
        return value if isinstance(value, bool) else None
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    return value if is_number and math.isfinite(value) else None
