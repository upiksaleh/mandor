from collections.abc import Callable
from typing import Any, cast

import yaml

from mandor.sdk.errors import MandorError

_DUPLICATE_KEY = "duplicate key"


class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys, which would silently drop a project or a role."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[str] = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            if key.value in seen:
                raise yaml.constructor.ConstructorError(None, None, _DUPLICATE_KEY, key.start_mark)
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def parse_mapping(text: str, invalid: Callable[[str], MandorError]) -> dict[Any, Any]:
    """Parse a YAML mapping. `invalid` turns a reason, free of file content, into the error."""
    try:
        content = yaml.load(text, Loader=_UniqueKeyLoader)
    except (yaml.YAMLError, ValueError) as error:
        # The parser quotes the offending text, which may be a secret, so only keep the position.
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        is_duplicate = getattr(error, "problem", None) == _DUPLICATE_KEY
        raise invalid(f"{_DUPLICATE_KEY if is_duplicate else 'not valid YAML'}{where}") from None
    if content is None:
        return {}
    if not isinstance(content, dict):
        raise invalid("the top level must be a mapping")
    return cast(dict[Any, Any], content)
