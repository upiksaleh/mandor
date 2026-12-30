import json
import math
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, cast

from jinja2 import StrictUndefined, TemplateSyntaxError, UndefinedError, meta, nodes
from jinja2.sandbox import SandboxedEnvironment

from mandor.core.operations.model import InputValue
from mandor.core.workflows.model import Fields, InputField, InputType
from mandor.sdk.errors import ErrorCode, MandorError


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


CONTEXT_FIELDS: Mapping[str, Fields] = {
    "project": ("name",),
    "repository": ("name", "provider", "external_ref", "role", "default_branch"),
    "agent": ("name", "role"),
    "operation": ("id", "workflow"),
}
"""What a prompt may use besides its inputs."""

WORK_ITEM_FIELDS: Mapping[str, Fields] = {
    "work_item": ("title", "body", "url", "external_ref", "labels"),
}
"""What the inputs of a trigger may use."""


def template_problems(source: str, known: Mapping[str, Fields]) -> list[str]:
    """Find what would only fail once an agent is about to start, such as a misspelled field."""
    environment = _environment()
    try:
        environment.from_string(source)
        tree = environment.parse(source)
    except TemplateSyntaxError as error:
        return [f"line {error.lineno}: {error.message}"]
    return list(dict.fromkeys(_problems(tree, known)))


def _problems(tree: nodes.Template, known: Mapping[str, Fields]) -> Iterator[str]:
    for name in sorted(meta.find_undeclared_variables(tree) - known.keys()):
        yield f"unknown variable {name}"
    for node in tree.find_all((nodes.Include, nodes.Import, nodes.FromImport, nodes.Extends)):
        yield f"line {node.lineno}: a prompt cannot load another template"
    # find_undeclared_variables() only knows top-level names, so fields are checked here.
    checked: set[int] = set()
    for node in tree.find_all((nodes.Getattr, nodes.Getitem)):
        field = _field(node)
        level = _level(node.node, known)
        if level:
            name, fields = level
            checked.add(id(node.node))
            if field is None:
                yield f"line {node.lineno}: name the field of {name} directly"
            elif field not in fields:
                yield f"line {node.lineno}: unknown variable {name}.{field}"
        elif isinstance(field, str) and field.startswith("_"):
            yield f"line {node.lineno}: {field} is not accessible"
    for node in tree.find_all((nodes.Name, nodes.Getattr, nodes.Getitem)):
        level = _level(node, known)
        if level and id(node) not in checked:
            yield f"line {node.lineno}: {level[0]} can only be used as {level[0]}.<field>"


def _level(node: nodes.Node, known: Mapping[str, Fields]) -> tuple[str, Fields] | None:
    """Return the name of a node and the fields it has, unless it is a value or unknown."""
    if isinstance(node, nodes.Name):
        return (node.name, known[node.name]) if node.name in known else None
    if isinstance(node, nodes.Getattr | nodes.Getitem) and (above := _level(node.node, known)):
        name, fields = above
        field = _field(node)
        if isinstance(fields, Mapping) and field in fields:
            return f"{name}.{field}", cast(Mapping[str, Fields], fields)[field]
    return None


def _field(node: nodes.Getattr | nodes.Getitem) -> Any:
    if isinstance(node, nodes.Getattr):
        return node.attr
    return node.arg.value if isinstance(node.arg, nodes.Const) else None


class _Level:
    """Fields by name. Unlike a dict, it has no methods that one such as `items` could be."""

    def __init__(self, fields: Mapping[str, object]) -> None:
        self.__fields = fields

    def __getitem__(self, name: str) -> object:
        value = self.__fields[name]
        if isinstance(value, MandorError):
            raise value
        return _Level(cast(Mapping[str, object], value)) if isinstance(value, Mapping) else value


def render(
    body: str, context: Mapping[str, Mapping[str, object]], subject: str = "the prompt"
) -> str:
    """Render once, so template syntax inside a value stays plain text.

    A `MandorError` instead of a value is raised when the template uses it. `subject` names the
    template in errors.
    """
    variables = {name: _Level(fields) for name, fields in context.items()}
    try:
        return _environment().from_string(body).render(variables)
    except MandorError:
        raise
    except UndefinedError as error:
        raise MandorError(
            ErrorCode.PROMPT_CONTEXT_INCOMPLETE,
            f"{subject} uses a value that was not given: {error.message}",
        ) from error
    except Exception as error:
        # A template can raise anything, and the text of the error may quote an input.
        raise MandorError(
            ErrorCode.PROMPT_TEMPLATE_INVALID,
            f"{subject} cannot be rendered with these inputs: {type(error).__name__}",
        ) from error


def _environment() -> SandboxedEnvironment:
    # The output is plain text for an agent, so HTML escaping would only damage it.
    environment = SandboxedEnvironment(
        undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True
    )
    environment.globals = {}
    return environment
