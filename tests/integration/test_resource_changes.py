"""Planning, applying, and synchronizing labels, with a GitHub that is also changed by hand."""

import os
import pty
import re
import signal
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from mandor.core.audit import AuditRecord
from mandor.core.resources.model import LifecycleState, ManagedResource

TITLE = "example/app github label ready-dev"
PATH = "/repos/owner/app/labels/ready-dev"
LABEL = "{{provider: github, kind: label, project: example, name: {}, spec: {{color: 'ededed'}}{}}}"
FIELD = (
    "{provider: github, kind: project_field, project: example, name: worker, "
    "spec: {data_type: text}}"
)
CREATED = {"name": "ready-dev", "color": "1d76db", "description": "Ready for an agent"}


def _label(name: str, more: str = "") -> str:
    return LABEL.format(name, more)


def _stored(site: Any, name: str = "ready-dev") -> ManagedResource:
    resources: Sequence[ManagedResource] = site.read(lambda uow: uow.resources.list())
    return next(resource for resource in resources if resource.logical_name == name)


def _audit(site: Any) -> list[AuditRecord]:
    records: Sequence[AuditRecord] = site.read(lambda uow: uow.audit.list())
    return [record for record in records if not record.command.startswith("bootstrap")]


def _apply(site: Any, *arguments: str) -> str:
    return site.run("resource", "apply", "--yes", *arguments)


# Plan


def test_plan_shows_everything_and_stores_nothing(resource_site: Any) -> None:
    site = resource_site
    make = site.github.make
    names = ("same", "changed", "missing", "watched")
    watched = _label("watched", ", ownership: observed")
    site.declare(*map(_label, names[:3]), watched, FIELD)
    make("owner/app", "same")
    make("owner/app", "changed", color="000000", archived_at="2026-01-01T00:00:00Z")
    make("owner/app", "watched", color="000000")
    before = [_stored(site, name) for name in names] if site.run("project", "list") else []
    assert site.run("resource", "plan").splitlines() == [
        "unsupported    example github project_field worker",
        "needs --adopt  example/app github label changed",
        '    color: "000000" -> "ededed"',
        "    archived: true -> false",
        "create         example/app github label missing",
        '    color: "ededed"',
        "no change      example/app github label same",
        "read only      example/app github label watched",
        '    color: "000000" -> "ededed"',
    ]
    assert [_stored(site, name) for name in names] == before
    assert _audit(site) == []
    assert site.github.changes == []


def test_only_what_is_named_is_looked_at(resource_site: Any) -> None:
    resource_site.declare(_label("one"), _label("two"))
    assert resource_site.run("resource", "plan", "two", "--project", "example").splitlines() == [
        "create         example/app github label two",
        '    color: "ededed"',
    ]
    assert [r.path for r in resource_site.github.requests if "labels" in r.path] == [
        "/repos/owner/app/labels/two"
    ]


@pytest.mark.parametrize("command", ["validate", "plan", "apply", "update", "status", "sync"])
def test_unknown_name_stops_before_anything_changes(resource_site: Any, command: str) -> None:
    options = ["--yes"] if command in ("apply", "update") else []
    result = resource_site.invoke("resource", command, "ready-dev", "redy-dev", *options)
    assert result.exit_code == 1
    assert result.stderr.startswith("RESOURCE_NOT_FOUND: no declared resource named redy-dev\n")
    arguments = ["ready-dev"] if command == "update" else []
    result = resource_site.invoke("resource", command, *arguments, "--project", "other")
    assert result.stderr.startswith("PROJECT_NOT_FOUND: ")
    assert resource_site.github.requests == []


def test_update_needs_a_name(resource_site: Any) -> None:
    assert resource_site.invoke("resource", "update", "--yes").exit_code == 2


# Apply


def test_label_is_made_once(resource_site: Any) -> None:
    shown = _apply(resource_site).splitlines()
    assert shown[:3] == [
        f"create         {TITLE}",
        '    color: "1d76db"',
        '    description: "Ready for an agent"',
    ]
    assert re.fullmatch(f"created  {TITLE}  run_[a-z2-7]{{12}}", shown[3])
    assert resource_site.github.changes == [("POST", "/repos/owner/app/labels", CREATED)]
    assert _stored(resource_site).lifecycle_state is LifecycleState.IN_SYNC
    assert _apply(resource_site) == f"no change      {TITLE}\n"
    assert len(resource_site.github.changes) == 1


def test_text_that_github_tidies_up_is_not_different_forever(resource_site: Any) -> None:
    text = resource_site.config_file.read_text()
    folded = text.replace(
        "description: Ready for an agent", 'description: " Ready for\\n an agent\\n"'
    )
    assert folded != text
    resource_site.config_file.write_text(folded)
    _apply(resource_site)
    assert resource_site.github.changes == [("POST", "/repos/owner/app/labels", CREATED)]
    assert _apply(resource_site) == f"no change      {TITLE}\n"


def test_update_changes_only_what_is_named_and_different(resource_site: Any) -> None:
    resource_site.declare(_label("one"), _label("two"))
    _apply(resource_site)
    for label in resource_site.github.labels["owner/app"].values():
        label.update(color="000000", description="by hand")
    done = resource_site.run("resource", "update", "two", "--yes").splitlines()[-1]
    assert done.startswith("updated  example/app github label two  run_")
    assert resource_site.github.changes[2:] == [
        ("PATCH", "/repos/owner/app/labels/two", {"color": "ededed"})
    ]


def test_label_of_somebody_else_is_only_overwritten_when_told_to(resource_site: Any) -> None:
    label = resource_site.github.make("owner/app", "ready-dev", color="000000")
    result = resource_site.invoke("resource", "apply", "--yes")
    assert result.exit_code == 1
    assert result.stdout.splitlines()[0] == f"needs --adopt  {TITLE}"
    assert f"failed   {TITLE}\n    RESOURCE_OWNERSHIP_REQUIRED: " in result.stdout
    # Not even after mandor has seen it.
    assert resource_site.run("resource", "sync").startswith(f"drifted   {TITLE}\n")
    assert resource_site.invoke("resource", "apply", "--yes").exit_code == 1
    assert label["color"] == "000000"
    assert resource_site.github.changes == []

    assert "updated" in _apply(resource_site, "--adopt")
    assert label["color"] == "1d76db"
    # From now on it is one of mandor.
    label["color"] = "000000"
    assert "updated" in _apply(resource_site)
    assert _audit(resource_site)[-1].policy_decision == "managed by mandor"


def test_label_that_took_the_name_of_an_old_one_belongs_to_somebody_else(
    resource_site: Any,
) -> None:
    _apply(resource_site)
    resource_site.github.labels["owner/app"].clear()
    assert "not there when mandor last looked" in resource_site.run("resource", "sync")
    resource_site.github.make("owner/app", "ready-dev", color="000000")
    for _ in range(2):
        assert resource_site.run("resource", "plan").startswith("needs --adopt")
        resource_site.run("resource", "sync")


def test_label_that_is_already_right_is_taken_without_a_change(resource_site: Any) -> None:
    label = resource_site.github.make(
        "owner/app", "ready-dev", color="1d76db", description="Ready for an agent"
    )
    assert _apply(resource_site) == f"no change      {TITLE}\n"
    assert resource_site.github.changes == []
    assert _stored(resource_site).external_ref == str(label["id"])
    label["color"] = "000000"
    assert "updated" in _apply(resource_site)


def test_observed_label_is_read_and_never_changed(resource_site: Any) -> None:
    resource_site.declare(_label("watched", ", ownership: observed"))
    assert resource_site.run("resource", "plan").splitlines() == [
        "read only      example/app github label watched",
        '    color: "ededed"',
    ]
    for options in ((), ("--adopt",)):
        result = resource_site.invoke("resource", "apply", "--yes", *options)
        assert result.exit_code == 1
        assert "RESOURCE_OWNERSHIP_REQUIRED: its ownership is observed" in result.stdout
    label = resource_site.github.make("owner/app", "watched")
    assert _apply(resource_site) == "no change      example/app github label watched\n"
    label["color"] = "000000"
    assert resource_site.run("resource", "sync").startswith("drifted   ")
    # Having watched it gives no right to change it.
    resource_site.declare(_label("watched"))
    assert resource_site.invoke("resource", "apply", "--yes").exit_code == 1
    assert resource_site.github.changes == []


def test_archived_label_is_put_back_to_use(resource_site: Any) -> None:
    _apply(resource_site)
    label = resource_site.github.labels["owner/app"]["ready-dev"]
    label["archived_at"] = "2026-01-01T00:00:00Z"
    shown = resource_site.run("resource", "sync")
    assert shown.startswith(f"drifted   {TITLE}\n")
    assert "    archived: true -> false\n" in shown
    assert "updated" in _apply(resource_site)
    assert label["archived_at"] is None


def test_one_refusal_does_not_stop_the_others(resource_site: Any) -> None:
    resource_site.declare(*map(_label, ("one", "three", "two")))
    refusal = {"message": "Validation Failed", "errors": [{"code": "invalid", "field": "color"}]}
    path = "/repos/owner/app/labels/three"
    make = resource_site.github.make
    make("owner/app", "three", color="ededed")
    _apply(resource_site)
    resource_site.github.labels["owner/app"].pop("one")
    resource_site.github.labels["owner/app"].pop("two")
    resource_site.github.labels["owner/app"]["three"]["color"] = "000000"
    resource_site.github.answer("PATCH", path, 422, refusal)
    result = resource_site.invoke("resource", "apply", "--yes")
    assert result.exit_code == 1
    assert [line.split()[0] for line in result.stdout.splitlines() if "run_" in line] == [
        "created",
        "failed",
        "created",
    ]
    assert "RESOURCE_SPEC_INVALID: GitHub refuses it: 422 Validation Failed (color: invalid)" in (
        result.stdout
    )
    status = resource_site.run("resource", "status", "three")
    assert status.startswith("error     example/app github label three\n")
    assert "    last error: RESOURCE_SPEC_INVALID: GitHub refuses it: " in status

    resource_site.github.answers.clear()
    before = len(resource_site.github.changes)
    _apply(resource_site)
    assert [found[1] for found in resource_site.github.changes[before:]] == [path]
    assert "last error" not in resource_site.run("resource", "status")


def test_project_field_is_reported_and_holds_nobody_up(resource_site: Any) -> None:
    resource_site.declare(FIELD, _label("one"))
    result = resource_site.invoke("resource", "apply", "--yes")
    assert result.exit_code == 1
    assert "RESOURCE_UNSUPPORTED_OPERATION: " in result.stdout
    assert "created  example/app github label one  run_" in result.stdout
    assert not [found for found in resource_site.github.requests if "worker" in found.path]
    result = resource_site.invoke("resource", "sync")
    assert result.exit_code == 1
    assert result.stdout.startswith("declared  example github project_field worker\n")


def test_missing_credential_is_reported_and_changes_nothing(
    resource_site: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MANDOR_GITHUB_TOKEN")
    reason = "ACTOR_NOT_AVAILABLE: cannot read the credential MANDOR_GITHUB_TOKEN"
    for command in (("plan",), ("apply", "--yes"), ("sync",)):
        result = resource_site.invoke("resource", *command)
        assert result.exit_code == 1
        assert result.stdout.count(reason) == 1
    assert resource_site.run("resource", "status").startswith("error     ")
    assert resource_site.github.requests == []


# Confirmation and changes in between


def _in_terminal(site: Any, *arguments: str) -> tuple[subprocess.Popen[bytes], int]:
    """Start a command that asks, and return it with our end of its terminal."""
    ours, theirs = pty.openpty()
    command = site.github.command("--config", str(site.config_file), *arguments)
    process = subprocess.Popen(command, stdin=theirs, stdout=subprocess.PIPE, stderr=theirs)
    os.close(theirs)
    return process, ours


def _read_until(process: subprocess.Popen[bytes], text: str) -> str:
    assert process.stdout is not None
    shown = b""
    while text.encode() not in shown:
        character = process.stdout.read(1)
        assert character, shown.decode()
        shown += character
    return shown.decode()


def _answer(process: subprocess.Popen[bytes], terminal: int, answer: str) -> tuple[int, str]:
    os.write(terminal, f"{answer}\n".encode())
    output, _ = process.communicate(timeout=30)
    os.close(terminal)
    return process.returncode, output.decode()


def test_nothing_changes_without_a_terminal_or_a_yes(resource_site: Any) -> None:
    result = resource_site.invoke("resource", "apply")
    assert result.exit_code == 1
    assert result.stdout.startswith(f"create         {TITLE}\n")
    assert result.stderr.startswith("RESOURCE_CHANGE_REQUIRES_APPROVAL: cannot ask")
    process, terminal = _in_terminal(resource_site, "resource", "apply")
    _read_until(process, "Make these changes?")
    assert _answer(process, terminal, "n")[0] == 1
    assert resource_site.github.changes == []
    assert _stored(resource_site).lifecycle_state is LifecycleState.DECLARED


def test_yes_in_a_terminal_changes_it(resource_site: Any) -> None:
    process, terminal = _in_terminal(resource_site, "resource", "apply")
    _read_until(process, "Make these changes?")
    code, output = _answer(process, terminal, "y")
    assert code == 0
    assert f"created  {TITLE}  run_" in output


@pytest.mark.parametrize("who", ["somebody on GitHub", "somebody in the configuration"])
def test_change_after_the_question_is_not_overwritten(resource_site: Any, who: str) -> None:
    _apply(resource_site)
    label = resource_site.github.labels["owner/app"]["ready-dev"]
    label["color"] = "000000"
    process, terminal = _in_terminal(resource_site, "resource", "apply")
    _read_until(process, "Make these changes?")
    if who == "somebody on GitHub":
        label["color"] = "ffffff"
    else:
        text = resource_site.config_file.read_text()
        resource_site.config_file.write_text(text.replace("1D76DB", "FBCA04"))
    code, output = _answer(process, terminal, "y")
    assert code == 1
    assert "RESOURCE_DRIFT_DETECTED: " in output
    assert len(resource_site.github.changes) == 1
    assert _stored(resource_site).lifecycle_state is LifecycleState.DRIFTED
    # Looking again is all it takes.
    assert "updated" in _apply(resource_site)


def test_declaration_that_changes_after_the_question_is_not_called_in_sync(
    resource_site: Any,
) -> None:
    resource_site.declare(_label("one"), _label("two"))
    _apply(resource_site)
    resource_site.github.labels["owner/app"].pop("two")
    process, terminal = _in_terminal(resource_site, "resource", "apply")
    assert "no change      example/app github label one" in _read_until(process, "changes?")
    text = resource_site.config_file.read_text()
    one = "name: one, spec: {color: "
    resource_site.config_file.write_text(text.replace(f"{one}'ededed'", f"{one}'000000'"))
    assert _answer(process, terminal, "y")[0] == 0
    assert _stored(resource_site, "two").lifecycle_state is LifecycleState.IN_SYNC
    assert _stored(resource_site, "one").lifecycle_state is LifecycleState.DRIFTED


def test_label_made_at_the_same_moment_is_not_mistaken_for_ours(resource_site: Any) -> None:
    github = resource_site.github
    github.before["POST", "/repos/owner/app/labels"] = lambda: github.make(
        "owner/app", "ready-dev", color="000000"
    )
    result = resource_site.invoke("resource", "apply", "--yes")
    assert "RESOURCE_DRIFT_DETECTED: GitHub refuses it: 422 Validation Failed" in result.stdout
    assert github.labels["owner/app"]["ready-dev"]["color"] == "000000"
    assert resource_site.run("resource", "plan").startswith("needs --adopt")


def test_command_that_dies_after_github_answered_is_made_up_for(resource_site: Any) -> None:
    github = resource_site.github
    arguments = ("--config", str(resource_site.config_file), "resource", "apply", "--yes")
    process = subprocess.Popen(github.command(*arguments), stdout=subprocess.PIPE)
    make = github.make

    def make_and_kill(*args: Any, **fields: Any) -> Any:
        label = make(*args, **fields)
        process.send_signal(signal.SIGKILL)
        process.wait()
        return label

    github.make = make_and_kill
    process.communicate(timeout=30)
    github.make = make
    assert process.returncode == -signal.SIGKILL
    assert len(github.changes) == 1
    status = resource_site.run("resource", "status")
    assert status.startswith(f"planned   {TITLE}\n    a change is going on or was interrupted")

    assert _apply(resource_site) == f"no change      {TITLE}\n"
    assert len(github.changes) == 1
    assert _stored(resource_site).lifecycle_state is LifecycleState.IN_SYNC
    # What the dead command did can still be explained.
    [started] = [record for record in _audit(resource_site) if record.operation_id]
    shown = resource_site.run("audit", "show", started.operation_id)
    assert "apply_resource started" in shown
    assert "succeeded" not in shown


# Sync


def test_sync_only_changes_what_mandor_knows(resource_site: Any) -> None:
    text = resource_site.config_file.read_text()
    shown = resource_site.run("resource", "sync").splitlines()
    assert shown[0] == f"drifted   {TITLE}"
    assert shown[2] == "    not there when mandor last looked"
    label = resource_site.github.make("owner/app", "ready-dev", color="000000")
    shown = resource_site.run("resource", "sync").splitlines()
    assert shown[0] == f"drifted   {TITLE}"
    assert f"    external ref: {label['id']}" in shown
    assert '    color: "000000" -> "1d76db"' in shown
    assert resource_site.run("resource", "status").splitlines() == shown
    assert resource_site.config_file.read_text() == text
    assert resource_site.github.changes == []


def test_label_that_cannot_be_read_keeps_what_was_known(resource_site: Any) -> None:
    _apply(resource_site)
    before = _stored(resource_site)
    resource_site.github.answer("GET", PATH, 403, {"message": "Not now"})
    result = resource_site.invoke("resource", "sync")
    assert result.exit_code == 1
    assert result.stdout.startswith(f"error     {TITLE}\n")
    assert "    ACTOR_NOT_AVAILABLE: GitHub does not allow it: 403 Not now" in result.stdout
    after = _stored(resource_site)
    assert (after.observed_spec, after.external_ref) == (before.observed_spec, before.external_ref)
    resource_site.github.answers.clear()
    assert resource_site.run("resource", "sync").startswith(f"in_sync   {TITLE}\n")


# Audit


def test_every_change_can_be_explained(resource_site: Any) -> None:
    label = resource_site.github.make("owner/app", "ready-dev", color="000000")
    run = _apply(resource_site, "--adopt").split()[-1]
    started, done = _audit(resource_site)
    assert (started.result, done.result) == ("started", "succeeded")
    for record in (started, done):
        assert record.command == "apply_resource"
        assert record.operation_id == run
        assert record.effective_actor == "github:octocat"
        assert (record.project, record.repository) == ("example", "app")
        assert (record.resource_provider, record.resource_kind) == ("github", "label")
        assert record.policy_decision == "taken over with --adopt"
        assert record.change_plan == (
            'update color "000000" -> "1d76db", description "" -> "Ready for an agent"'
        )
        assert record.desired_digest is not None
        assert record.observed_digest is not None
        assert record.desired_digest != record.observed_digest
    shown = resource_site.run("audit", "show", run)
    assert "    actor: github:octocat\n" in shown
    assert f"    summary: {TITLE}\n" in shown
    assert '    change: update color "000000" -> "1d76db"' in shown

    label["color"] = "ffffff"
    resource_site.github.answer("PATCH", PATH, 502)
    result = resource_site.invoke("resource", "apply", "--yes")
    [run] = re.findall("run_[a-z2-7]+", result.stdout)
    shown = resource_site.run("audit", "show", run)
    assert "apply_resource failed" in shown
    assert "    error: RESOURCE_PROVIDER_UNAVAILABLE\n" in shown


def test_look_without_news_is_not_audited(resource_site: Any) -> None:
    _apply(resource_site)
    before = _audit(resource_site)
    resource_site.run("resource", "sync")
    _apply(resource_site)
    assert _audit(resource_site) == before
    resource_site.github.labels["owner/app"].clear()
    resource_site.run("resource", "sync")
    assert (_audit(resource_site)[-1].command, _audit(resource_site)[-1].result) == (
        "sync_resource",
        "drifted",
    )


def test_credentials_are_in_no_file_and_on_no_screen(resource_site: Any, github: Any) -> None:
    folder: Path = resource_site.folder
    (folder / "app.pem").write_text(github.private_key)
    text = resource_site.config_file.read_text()
    app = "client_id: Iv23liExample, credential_ref: 'file://app.pem'"
    resource_site.config_file.write_text(
        text.replace("credential_ref: 'env://MANDOR_GITHUB_TOKEN'", app)
    )
    shown = _apply(resource_site) + resource_site.run("resource", "sync")
    github.answer("GET", PATH, 401, {"message": "Bad credentials"})
    shown += resource_site.invoke("resource", "sync").output
    shown += resource_site.invoke("doctor").output + resource_site.run("plugin", "list")
    assert "mandor acts as github:octoapp[bot]" in shown
    stored = b"".join(path.read_bytes() for path in (folder / "var").rglob("*") if path.is_file())
    secrets = {found.authorization.split()[-1] for found in github.requests}
    assert len(secrets) >= 4
    for secret in (*secrets, *github.private_key.splitlines()):
        assert secret not in shown
        assert secret.encode() not in stored
