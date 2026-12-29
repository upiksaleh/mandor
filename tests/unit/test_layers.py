"""Imports may only point inwards: interfaces -> application -> domain."""

import ast
import sys
from pathlib import Path

import pytest

import mandor

PACKAGE_ROOT = Path(mandor.__file__).parent
APPLICATION_FORBIDDEN = (
    "mandor.adapters",
    "mandor.composition",
    "mandor.infrastructure",
    "mandor.interfaces",
    "aiosqlite",
    "alembic",
    "fastapi",
    "fastmcp",
    "githubkit",
    "sqlalchemy",
    "sqlite3",
)


def _imported_names(source: str, package: str) -> set[str]:
    """Return absolute dotted names, including `from package import module`."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parents = package.split(".")
                anchor = ".".join(parents[: len(parents) - node.level + 1])
                base = f"{anchor}.{base}" if base else anchor
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def _is_within(name: str, module: str) -> bool:
    return name == module or name.startswith(f"{module}.")


def violations(layer: str, source: str, package: str | None = None) -> set[str]:
    names = _imported_names(source, package or f"mandor.{layer}")
    if layer == "domain":
        return {
            name
            for name in names
            if name.split(".")[0] not in sys.stdlib_module_names
            and not _is_within(name, "mandor.domain")
        }
    return {
        name for name in names if any(_is_within(name, banned) for banned in APPLICATION_FORBIDDEN)
    }


@pytest.mark.parametrize("layer", ["domain", "application"])
def test_layer_imports_only_what_it_may(layer: str) -> None:
    found = {
        str(path.relative_to(PACKAGE_ROOT)): bad
        for path in (PACKAGE_ROOT / layer).rglob("*.py")
        if (
            bad := violations(
                layer,
                path.read_text(encoding="utf-8"),
                ".".join(("mandor", *path.parent.relative_to(PACKAGE_ROOT).parts)),
            )
        )
    }
    assert found == {}


@pytest.mark.parametrize(
    ("layer", "source"),
    [
        ("domain", "import sqlalchemy"),
        ("domain", "from sqlalchemy.orm import Session"),
        ("domain", "from mandor.application import ports"),
        ("domain", "from ..application import ports"),
        ("domain", "def f():\n    import pydantic"),
        ("application", "import mandor.infrastructure.config"),
        ("application", "from mandor.infrastructure import config"),
        ("application", "from mandor import infrastructure"),
        ("application", "from ..infrastructure import config"),
        ("application", "from mandor.interfaces.cli import app"),
        ("application", "import fastapi"),
    ],
)
def test_forbidden_import_is_reported(layer: str, source: str) -> None:
    assert violations(layer, source)


@pytest.mark.parametrize(
    ("layer", "source"),
    [
        ("domain", "import dataclasses\nfrom mandor.domain.common import ids"),
        ("application", "from mandor.domain.common.errors import MandorError"),
        ("application", "from . import ports"),
    ],
)
def test_allowed_import_is_not_reported(layer: str, source: str) -> None:
    assert violations(layer, source) == set()
