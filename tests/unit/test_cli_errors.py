import re

import pytest
import typer
from typer.testing import CliRunner

from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.interfaces.cli.app import main
from mandor.interfaces.cli.errors import ErrorReportingGroup


def _app_raising(error: Exception) -> typer.Typer:
    app = typer.Typer(cls=ErrorReportingGroup)
    app.callback()(main)
    nested = typer.Typer()
    app.add_typer(nested, name="nested")

    @app.command()
    def fail() -> None:
        raise error

    nested.command("fail")(fail)
    nested.command("other")(fail)
    return app


@pytest.mark.parametrize("arguments", [["fail"], ["nested", "fail"]])
def test_expected_error_looks_the_same_everywhere(arguments: list[str]) -> None:
    app = _app_raising(MandorError(ErrorCode.PROJECT_NOT_FOUND, "no project named x"))
    result = CliRunner().invoke(app, arguments)
    assert result.exit_code == 1
    assert result.stdout == ""
    assert re.fullmatch(
        r"PROJECT_NOT_FOUND: no project named x\ncorrelation ID: cor_[a-z2-7]{12}\n", result.stderr
    )


def test_correlation_id_of_the_raiser_is_kept() -> None:
    error = MandorError(ErrorCode.PROJECT_NOT_FOUND, "x", correlation_id="cor_original")
    result = CliRunner().invoke(_app_raising(error), ["fail"])
    assert "correlation ID: cor_original" in result.stderr


def test_unexpected_error_is_not_disguised() -> None:
    error = RuntimeError("bug")
    result = CliRunner().invoke(_app_raising(error), ["fail"])
    assert result.exception is error
    assert result.stderr == ""
