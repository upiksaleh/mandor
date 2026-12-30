"""What may be declared, and how the database follows the configuration. GitHub is never asked."""

import json
import socket
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.core.resources.model import LifecycleState, ManagedResource, prompt_key

LABEL = "{{provider: github, kind: label, project: example, name: {}, spec: {{color: 'ededed'}}{}}}"
FIELD = "{{provider: github, kind: project_field, project: example, name: worker{}}}"


def _label(name: str, more: str = "") -> str:
    return LABEL.format(name, more)


def _stored(site: Any) -> dict[str, ManagedResource]:
    resources: Sequence[ManagedResource] = site.read(lambda uow: uow.resources.list())
    return {resource.logical_name: resource for resource in resources}


def _write_file(site: Any, name: str, *resources: str, version: int = 1) -> Path:
    path = site.folder / ".mandor" / "resources" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = "".join(f"  - {resource}\n" for resource in resources)
    path.write_text(f"version: {version}\ndesired:\n{entries}")
    return path


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.mark.parametrize(
    ("name", "key"),
    [("ready-dev", "ready_dev"), ("Needs: Plan", "needs__plan"), ("🚀 v2", "__v2")],
)
def test_prompts_call_a_resource_by_its_key(name: str, key: str) -> None:
    assert prompt_key(name) == key


def test_resource_is_declared_without_asking_anybody(
    resource_site: Any, no_network: None, tmp_path_factory: pytest.TempPathFactory
) -> None:
    title = "example/app github label ready-dev"
    assert resource_site.run("resource", "validate") == f"valid  {title}\n"
    assert resource_site.run("resource", "status") == f"declared  {title}\n"
    config = tmp_path_factory.mktemp("new") / "mandor.yaml"
    assert CliRunner().invoke(app, ["--config", str(config), "init"]).exit_code == 0


def test_example_of_init_only_has_to_be_uncommented(tmp_path: Path) -> None:
    path = tmp_path / "mandor.yaml"
    config = ["--config", str(path)]
    assert CliRunner().invoke(app, [*config, "init"]).exit_code == 0
    text, projects = path.read_text().split("# projects:\n")
    head, resources = text.split("# resources:\n")
    resources, middle = resources.split("\n\n", 1)
    uncommented = [line.removeprefix("# ") for line in resources.splitlines()]
    path.write_text(
        "\n".join((head, "resources:", *uncommented, middle, "projects:", ""))
        + projects.replace("# ", "")
    )
    result = CliRunner().invoke(app, [*config, "resource", "validate"])
    assert (result.exit_code, result.stderr) == (0, "")
    assert result.stdout == "valid  example/app github label ready-dev\n"


def test_files_next_to_the_configuration_count_as_well(resource_site: Any) -> None:
    _write_file(resource_site, "more.yaml", _label("bug"), _label("chore"))
    lines = resource_site.run("resource", "status").splitlines()
    assert [line.split()[-1] for line in lines] == ["bug", "chore", "ready-dev"]


def test_repository_is_only_left_out_when_there_is_one(resource_site: Any) -> None:
    resource_site.declare(_label("bug"), repositories=("app", "docs"))
    result = resource_site.invoke("resource", "validate")
    assert result.exit_code == 1
    assert result.stderr.startswith("RESOURCE_SPEC_INVALID: invalid resources\n")
    assert "github label bug: name the repository; the project has app, docs" in result.stderr
    both = (_label("bug", ", repository: app"), _label("bug", ", repository: docs"))
    resource_site.declare(*both, repositories=("app", "docs"))
    lines = resource_site.run("resource", "status").splitlines()
    assert [line.split()[1] for line in lines] == ["example/app", "example/docs"]


@pytest.mark.parametrize(
    ("resource", "reason"),
    [
        (_label("bug").replace("github", "gitlab"), "provider gitlab is not supported; known "
         "providers: github"),
        (_label("bug").replace("label", "lable"), "kind lable is not supported; known kinds: "
         "label, project_field"),
        (_label("bug").replace("example", "other"), "there is no project other"),
        (_label("bug", ", repository: docs"), "there is no github repository docs; the project "
         "has app"),
        (FIELD.format(", repository: app, spec: {data_type: text}"), "a project_field is not in "
         "a repository"),
        (FIELD.format(", spec: {data_type: colour}"), "spec.data_type: "),
        (_label("bug").replace("'ededed'", "'#ededed'"), "spec.color: must be six hexadecimal"),
        (_label("bug").replace("'ededed'", "123456"), "spec.color: must be six hexadecimal"),
        (_label("'..'"), "name: GitHub cannot address a label with this name"),
        (_label("ready_dev"), "prompts cannot tell it from ready-dev, because both are called "
         "ready_dev there"),
    ],
)  # fmt: skip
def test_mistake_is_reported_with_its_place(
    resource_site: Any, no_network: None, resource: str, reason: str
) -> None:
    path = _write_file(resource_site, "more.yaml", resource)
    for command in (("resource", "validate"), ("config", "validate"), ("project", "list")):
        result = resource_site.invoke(*command)
        assert result.exit_code == 1
        assert result.stderr.startswith("RESOURCE_SPEC_INVALID: ")
        assert f"  {path}: " in result.stderr
        assert reason in result.stderr
    assert "fail  definitions: invalid resources" in resource_site.invoke("doctor").stdout


def test_every_mistake_is_reported_at_once(resource_site: Any) -> None:
    _write_file(resource_site, "a.yaml", _label("one", ", repository: x"), _label("ready-dev"))
    path = _write_file(resource_site, "b.yaml", _label("two", ", repository: y"))
    lines = resource_site.invoke("resource", "validate").stderr.splitlines()
    assert len(lines) == 5
    assert lines[2].endswith(f"is already declared in {resource_site.config_file}")
    assert lines[3].startswith(f"  {path}: ")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("version: 2\ndesired: []\n", "version: "),
        ("version: 1\n", "desired: "),
        ("version: 1\ndesired: [{provider: github}]\n", "desired.0.kind: "),
        ("version: 1\ndesired: [{token: ghp_secret}]\n", "desired.0.token: unknown key"),
        ("- a\n", "the top level must be a mapping"),
    ],
)
def test_file_with_another_shape_is_refused(resource_site: Any, text: str, reason: str) -> None:
    path = _write_file(resource_site, "more.yaml")
    path.write_text(text)
    result = resource_site.invoke("resource", "validate")
    assert result.stderr.startswith(f"RESOURCE_SPEC_INVALID: {path}: ")
    assert reason in result.stderr
    assert "ghp_secret" not in result.stderr


def test_unknown_ownership_is_a_mistake_in_the_configuration(resource_site: Any) -> None:
    resource_site.declare(_label("bug", ", ownership: mine"))
    result = resource_site.invoke("config", "validate")
    assert result.stderr.startswith("CONFIG_INVALID: ")
    assert "resources.desired.0.ownership: " in result.stderr


def test_loading_the_same_declarations_again_writes_nothing(resource_site: Any) -> None:
    def everything() -> object:
        return resource_site.read(_all)

    async def _all(uow: Any) -> object:
        return await uow.resources.list(), await uow.audit.list()

    resource_site.run("project", "list")
    before = everything()
    content = (resource_site.folder / "var" / "mandor.db").read_bytes()
    resource_site.run("resource", "status")
    resource_site.run("project", "list")
    assert everything() == before
    assert (resource_site.folder / "var" / "mandor.db").read_bytes() == content
    records: Any = resource_site.read(lambda uow: uow.audit.list())
    assert [(record.command, record.input_summary) for record in records] == [
        ("bootstrap_config", "example added"),
        ("bootstrap_resources", "example/app github label ready-dev added"),
    ]


def test_removed_declaration_leaves_an_orphan_that_can_return(resource_site: Any) -> None:
    resource_site.run("project", "list")
    before = _stored(resource_site)["ready-dev"]
    text = resource_site.config_file.read_text()
    resource_site.declare()
    assert resource_site.run("resource", "status").startswith("orphaned  example/app ")
    assert resource_site.run("resource", "plan") == "no resources\n"
    assert resource_site.invoke("resource", "plan", "ready-dev").stderr.startswith(
        "RESOURCE_NOT_FOUND: "
    )
    resource_site.config_file.write_text(text)
    resource_site.run("project", "list")
    assert _stored(resource_site)["ready-dev"] == before
    assert resource_site.github.requests == []


def test_orphan_that_was_seen_returns_as_what_it_was(resource_site: Any) -> None:
    resource_site.run("resource", "apply", "--yes")
    before = _stored(resource_site)["ready-dev"]
    text = resource_site.config_file.read_text()
    resource_site.declare()
    resource_site.run("project", "list")
    assert _stored(resource_site)["ready-dev"].lifecycle_state is LifecycleState.ORPHANED
    assert list(resource_site.github.labels["owner/app"]) == ["ready-dev"]
    resource_site.config_file.write_text(text)
    resource_site.run("project", "list")
    assert _stored(resource_site)["ready-dev"] == before


def test_removed_project_takes_its_resources_along(resource_site: Any) -> None:
    resource_site.run("project", "list")
    resource_site.config_file.write_text("version: 1\n")
    assert resource_site.run("resource", "status").startswith("orphaned  example/app ")
    records: Any = resource_site.read(lambda uow: uow.audit.list())
    assert [record.input_summary for record in records[-2:]] == [
        "example deactivated",
        "example/app github label ready-dev orphaned",
    ]


def test_changed_declaration_is_measured_by_what_mandor_last_saw(resource_site: Any) -> None:
    resource_site.run("resource", "apply", "--yes")
    asked = len(resource_site.github.requests)
    text = resource_site.config_file.read_text()
    resource_site.config_file.write_text(text.replace("1D76DB", "FBCA04"))
    status = resource_site.run("resource", "status").splitlines()
    assert status[0] == "drifted   example/app github label ready-dev"
    assert '    color: "1d76db" -> "fbca04"' in status
    resource_site.config_file.write_text(text.replace("1D76DB", "1d76db"))
    assert resource_site.run("resource", "status").startswith("in_sync   example/app ")
    assert len(resource_site.github.requests) == asked


def test_update_that_adds_resources_keeps_everything_else(
    resource_site: Any, migrate_down: Callable[[Path, str], None]
) -> None:
    before = resource_site.run("project", "list")
    migrate_down(resource_site.folder / "var" / "mandor.db", "0011")
    assert "mandor db migrate" in resource_site.invoke("resource", "status").stderr
    resource_site.run("db", "migrate")
    assert resource_site.run("project", "list") == before
    assert resource_site.run("resource", "status").startswith("declared  ")


def test_stored_values_survive_json(resource_site: Any) -> None:
    resource_site.run("resource", "apply", "--yes")
    stored = _stored(resource_site)["ready-dev"]
    assert stored.desired_spec == {"color": "1D76DB", "description": "Ready for an agent"}
    assert stored.observed_spec == {
        "color": "1d76db",
        "description": "Ready for an agent",
        "archived": False,
    }
    assert json.loads(json.dumps(stored.observed_spec)) == stored.observed_spec
