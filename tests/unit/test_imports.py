"""Who may import whom. A package or an import that is missing from the table is refused."""

import ast
import sys
from pathlib import Path

import pytest

import mandor

ROOT = Path(mandor.__file__).parent

ALLOWED = {
    "sdk": {"yaml"},
    "core": {"sdk", "jinja2"},
    "worker": {"core", "sdk", "structlog"},
    "storage": {"core", "sdk", "alembic", "sqlalchemy"},
    "config": {"core", "sdk", "pydantic", "pydantic_settings", "sqlalchemy"},
    "plugins": {"sdk", "githubkit", "httpx2", "pydantic", "yaml"},
    "cli": {"app", "core", "sdk", "version", "typer"},
    "server": {
        "app",
        "core",
        "sdk",
        "version",
        "fastapi",
        "fastmcp",
        "pydantic",
        "starlette",
        "structlog",
        "uvicorn",
    },
}


def _imported(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # Relative imports would hide where a name comes from, so they are refused as well.
            base = "." * node.level + (node.module or "")
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def refused(package: str, source: str) -> set[str]:
    """Return the imports a module of the package may not have."""
    result: set[str] = set()
    for name in _imported(source):
        top, _, rest = name.partition(".")
        target = rest.split(".")[0] if top == "mandor" else top
        if top not in sys.stdlib_module_names and target not in {package, *ALLOWED[package]}:
            result.add(name)
    return result


@pytest.mark.parametrize("package", ALLOWED)
def test_package_imports_only_what_it_may(package: str) -> None:
    found = {
        str(path.relative_to(ROOT)): bad
        for path in (ROOT / package).rglob("*.py")
        if "migrations" not in path.parts
        and (bad := refused(package, path.read_text(encoding="utf-8")))
    }
    assert found == {}


def test_every_package_is_in_the_table() -> None:
    packages = {path.parent.name for path in ROOT.glob("*/__init__.py")}
    assert packages == ALLOWED.keys()


def test_plugins_do_not_import_each_other() -> None:
    found = {
        str(path.relative_to(ROOT)): name
        for path in (ROOT / "plugins").rglob("*.py")
        for name in _imported(path.read_text(encoding="utf-8"))
        if name.startswith("mandor.plugins.")
        and name.split(".")[2] != path.relative_to(ROOT / "plugins").parts[0].removesuffix(".py")
    }
    assert found == {}


def test_only_one_module_uses_the_library_for_github() -> None:
    found = {
        str(path.relative_to(ROOT))
        for path in ROOT.rglob("*.py")
        for name in _imported(path.read_text(encoding="utf-8"))
        if name.split(".")[0] in ("githubkit", "httpx2")
    }
    assert found == {"plugins/github/api.py"}


def test_rules_do_not_depend_on_use_cases() -> None:
    found = {
        str(path.relative_to(ROOT)): name
        for path in (ROOT / "core").rglob("model.py")
        for name in _imported(path.read_text(encoding="utf-8"))
        if "service" in name.split(".") or name.startswith("jinja2")
    }
    assert found == {}


@pytest.mark.parametrize(
    ("package", "source"),
    [
        ("core", "import sqlalchemy"),
        ("core", "from mandor.storage.tables import Base"),
        ("core", "from mandor import storage"),
        ("core", "def f():\n    import typer"),
        ("core", "from ..storage import tables"),
        ("sdk", "from mandor.core.ids import IdPrefix"),
        ("cli", "from mandor.storage.database import open_engine"),
        ("server", "from mandor.storage.database import open_engine"),
        ("plugins", "from mandor.core.audit import AuditRecord"),
    ],
)
def test_forbidden_import_is_reported(package: str, source: str) -> None:
    assert refused(package, source)
