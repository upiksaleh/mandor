from collections.abc import Collection, Iterator, Mapping
from types import SimpleNamespace

from jinja2 import StrictUndefined, TemplateSyntaxError, UndefinedError, meta, nodes
from jinja2.sandbox import SandboxedEnvironment

from mandor.domain.common.errors import ErrorCode, MandorError

CONTEXT_FIELDS: Mapping[str, Collection[str]] = {
    "project": ("name",),
    "repository": ("name", "provider", "external_ref", "role", "default_branch"),
    "agent": ("name", "role"),
    "operation": ("id", "workflow"),
}


def template_problems(source: str, inputs: Collection[str]) -> list[str]:
    """Find what would only fail once an agent is about to start, such as a misspelled field."""
    environment = _environment()
    try:
        environment.from_string(source)
        tree = environment.parse(source)
    except TemplateSyntaxError as error:
        return [f"line {error.lineno}: {error.message}"]
    return list(dict.fromkeys(_problems(tree, {**CONTEXT_FIELDS, "input": inputs})))


def _problems(tree: nodes.Template, known: Mapping[str, Collection[str]]) -> Iterator[str]:
    for name in sorted(meta.find_undeclared_variables(tree) - known.keys()):
        yield f"unknown variable {name}"
    for node in tree.find_all((nodes.Include, nodes.Import, nodes.FromImport, nodes.Extends)):
        yield f"line {node.lineno}: a prompt cannot load another template"
    # find_undeclared_variables() only knows top-level names, so fields are checked here.
    checked: set[int] = set()
    for node in tree.find_all((nodes.Getattr, nodes.Getitem)):
        if isinstance(node, nodes.Getattr):
            field = node.attr
        else:
            field = node.arg.value if isinstance(node.arg, nodes.Const) else None
        if isinstance(node.node, nodes.Name) and node.node.name in known:
            checked.add(id(node.node))
            if field is None:
                yield f"line {node.lineno}: name the field of {node.node.name} directly"
            elif field not in known[node.node.name]:
                yield f"line {node.lineno}: unknown variable {node.node.name}.{field}"
        elif isinstance(field, str) and field.startswith("_"):
            yield f"line {node.lineno}: {field} is not accessible"
    for node in tree.find_all(nodes.Name):
        if node.name in known and id(node) not in checked:
            yield f"line {node.lineno}: {node.name} can only be used as {node.name}.<field>"


def render(body: str, context: Mapping[str, Mapping[str, object]]) -> str:
    """Render once, so template syntax inside a value stays plain text."""
    # A namespace, unlike a dict, has no methods that a field such as `items` could collide with.
    variables = {name: SimpleNamespace(**fields) for name, fields in context.items()}
    try:
        return _environment().from_string(body).render(variables)
    except UndefinedError as error:
        raise MandorError(
            ErrorCode.PROMPT_CONTEXT_INCOMPLETE,
            f"the prompt uses a value that was not given: {error.message}",
        ) from error
    except Exception as error:
        # A template can raise anything, and the text of the error may quote an input.
        raise MandorError(
            ErrorCode.PROMPT_TEMPLATE_INVALID,
            f"the prompt cannot be rendered with these inputs: {type(error).__name__}",
        ) from error


def _environment() -> SandboxedEnvironment:
    # The output is plain text for an agent, so HTML escaping would only damage it.
    environment = SandboxedEnvironment(
        undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True
    )
    environment.globals.clear()
    return environment
