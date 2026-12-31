"""Whether an answer has the form that was asked for.

This knows the part of JSON Schema that agents accept for their answers as well. A schema that
uses more is refused when it is loaded, instead of being checked only halfway.
"""

import json
from collections.abc import Iterator, Mapping
from types import NoneType
from typing import Any, cast

_KINDS: Mapping[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (NoneType,),
}
_KNOWN = {
    *("$schema", "title", "description"),
    *("type", "enum", "properties", "required", "additionalProperties", "items"),
}


def schema_problems(schema: object, place: str = "the schema") -> Iterator[str]:
    """Find what mandor does not know how to check."""
    if not isinstance(schema, dict):
        yield f"{place} must be an object"
        return
    known = cast(dict[str, Any], schema)
    for name in known.keys() - _KNOWN:
        yield f"{place}: {name} is not supported"
    kinds = _kinds(known)
    if not kinds or not set(kinds) <= _KINDS.keys():
        yield f"{place}: type must be one of {', '.join(_KINDS)}, or a list of them"
    if not isinstance(known.get("additionalProperties", False), bool):
        yield f"{place}: additionalProperties must be true or false"
    properties = known.get("properties", {})
    if not isinstance(properties, dict):
        yield f"{place}: properties must be an object"
        return
    named = cast(dict[str, Any], properties)
    for name in known.get("required", []):
        if name not in named:
            yield f"{place}: {name} is required, but not among the properties"
    for name, inner in named.items():
        yield from schema_problems(inner, f"{place}.{name}")
    if "items" in known:
        yield from schema_problems(known["items"], f"{place}.items")


def read_answer(text: str, schema: Mapping[str, Any]) -> tuple[object, list[str]]:
    """Return the value of an answer, and everything that is wrong with it."""
    try:
        value = json.loads(text)
    except ValueError:
        return None, ["it is not JSON"]
    return value, list(_answer_problems(value, schema, "the answer"))


def _answer_problems(value: object, schema: Mapping[str, Any], place: str) -> Iterator[str]:
    kinds = _kinds(schema)
    if not any(_is_kind(value, kind) for kind in kinds):
        yield f"{place} must be {' or '.join(kinds)}"
        return
    if "enum" in schema and value not in schema["enum"]:
        yield f"{place} must be one of {json.dumps(schema['enum'])}"
    if isinstance(value, dict):
        fields = cast(dict[str, object], value)
        known = schema.get("properties", {})
        yield from (
            f"{place}.{n} is missing" for n in schema.get("required", []) if n not in fields
        )
        for name, inner in fields.items():
            if name in known:
                yield from _answer_problems(inner, known[name], f"{place}.{name}")
            elif schema.get("additionalProperties") is False:
                yield f"{place}.{name} is not a known field"
    if isinstance(value, list) and "items" in schema:
        for number, inner in enumerate(cast(list[object], value)):
            yield from _answer_problems(inner, schema["items"], f"{place}.{number}")


def _kinds(schema: Mapping[str, Any]) -> list[str]:
    kind = schema.get("type", [])
    return [kind] if isinstance(kind, str) else list(kind)


def _is_kind(value: object, kind: str) -> bool:
    # In Python, true and false are numbers.
    if isinstance(value, bool):
        return kind == "boolean"
    return isinstance(value, _KINDS[kind])
