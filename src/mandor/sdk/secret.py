"""Secrets. The configuration only names them, and mandor reads them when they are needed."""

import os
from pathlib import Path


class _Masked(str):
    """Libraries keep a key in objects of their own, and their `repr` would show it."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "'***'"


class Secret:
    """A value that no log, error, or `repr` shows by accident."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = _Masked(value)

    def __repr__(self) -> str:
        return "Secret('***')"

    def reveal(self) -> str:
        """Return the value, for the library that needs it."""
        return self._value


def secret_path(ref: str, folder: Path) -> Path | None:
    """Return the file that `file://<path>` names. A relative path starts at `folder`."""
    scheme, _, place = ref.partition("://")
    return folder / os.path.expanduser(place) if scheme == "file" else None
