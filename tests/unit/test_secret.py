from dataclasses import dataclass
from pathlib import Path

import pytest

from mandor.sdk import ErrorCode, MandorError, PluginContext, Secret

VALUE = "ghp_0123456789secret"


def _context(folder: Path, **environment: str) -> PluginContext:
    return PluginContext(
        data_path=folder, config_path=folder / "mandor.yaml", environment=environment
    )


def _refusal(context: PluginContext, ref: str) -> MandorError:
    with pytest.raises(MandorError) as caught:
        context.secret(ref)
    return caught.value


def test_secret_does_not_show_its_value() -> None:
    secret = Secret(VALUE)
    assert secret.reveal() == VALUE
    assert VALUE not in f"{secret} {secret!r} {[secret]} {secret!s}"


def test_value_stays_hidden_in_the_objects_of_a_library() -> None:
    @dataclass
    class Login:
        token: str

    login = Login(Secret(VALUE).reveal())
    assert f"token {login.token}" == f"token {VALUE}"
    assert VALUE not in repr(login)


def test_context_does_not_show_the_environment(tmp_path: Path) -> None:
    assert VALUE not in repr(_context(tmp_path, MANDOR_TOKEN=VALUE))


def test_secret_is_read_from_the_environment(tmp_path: Path) -> None:
    assert _context(tmp_path, TOKEN=f"{VALUE}\n").secret("env://TOKEN").reveal() == VALUE


def test_paths_are_those_of_the_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for file in (home / "key", tmp_path / "key"):
        file.write_text(f"{file}\n")
    context = _context(tmp_path)
    assert context.secret("file://~/key").reveal() == str(home / "key")
    assert context.secret("file://key").reveal() == str(tmp_path / "key")
    assert context.secret(f"file://{home}/key").reveal() == str(home / "key")


@pytest.mark.parametrize(
    ("ref", "reason"),
    [
        ("env://ABSENT", "ABSENT: the variable is not set"),
        ("env://EMPTY", "EMPTY: the variable is not set"),
        ("file://absent", "absent: No such file or directory"),
        ("file://.", ": Is a directory"),
        ("file://empty", "empty: the file is empty"),
        ("file://binary", "binary: it is not text"),
    ],
)
def test_missing_secret_is_named(tmp_path: Path, ref: str, reason: str) -> None:
    (tmp_path / "empty").touch()
    (tmp_path / "binary").write_bytes(b"\xff\xfe")
    refusal = _refusal(_context(tmp_path, EMPTY=" "), ref)
    assert refusal.code is ErrorCode.ACTOR_NOT_AVAILABLE
    assert refusal.message.startswith("cannot read the credential ")
    assert refusal.message.endswith(reason)


def test_secret_instead_of_a_reference_is_not_repeated(tmp_path: Path) -> None:
    refusal = _refusal(_context(tmp_path), VALUE)
    assert refusal.code is ErrorCode.CONFIG_INVALID
    assert VALUE not in refusal.message
