from importlib.metadata import version

from typer.testing import CliRunner

from mandor.interfaces.cli.app import app


def test_version_is_printed() -> None:
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout == f"mandor {version('mandor')}\n"
