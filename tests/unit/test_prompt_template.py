import pytest

from mandor.core.workflows.prompts import (
    CONTEXT_FIELDS,
    WORK_ITEM_FIELDS,
    render,
    template_problems,
)
from mandor.sdk.errors import ErrorCode, MandorError

KNOWN = {**CONTEXT_FIELDS, "input": ["task"]}


@pytest.mark.parametrize(
    "source",
    [
        "{{ project.name }} {{ repository['external_ref'] }} {{ input.task | upper }}",
        "{% if input.task is defined %}{{ input.task }}{% endif %}",
        "{% set words = input.task.split() %}{% for word in words %}{{ word }}{% endfor %}",
    ],
)
def test_known_fields_are_accepted(source: str) -> None:
    assert template_problems(source, KNOWN) == []


@pytest.mark.parametrize(
    ("source", "problem"),
    [
        ("{{ issue }}", "unknown variable issue"),
        ("{{ range(9) }}", "unknown variable range"),
        ("\n{{ input.taks }}", "line 2: unknown variable input.taks"),
        ("{{ input['taks'] }}", "line 1: unknown variable input.taks"),
        ("{{ repository.token }}", "line 1: unknown variable repository.token"),
        ("{{ input[project.name] }}", "line 1: name the field of input directly"),
        ("{{ input }}", "line 1: input can only be used as input.<field>"),
        ("{% set x = input %}{{ x.taks }}", "line 1: input can only be used as input.<field>"),
        ("{% for input in 'ab' %}{% endfor %}", "line 1: input can only be used as input.<field>"),
        ("{{ input.task.__class__ }}", "line 1: __class__ is not accessible"),
        ("{% include 'other.md' %}", "line 1: a prompt cannot load another template"),
        ("{{ input.task | nope }}", "line 1: No filter named 'nope'."),
        ("{{ input.task", "line 1: "),
    ],
)
def test_mistake_is_found_without_rendering(source: str, problem: str) -> None:
    [found] = template_problems(source, KNOWN)
    assert found.startswith(problem)


def test_trigger_only_knows_the_work_item() -> None:
    source = "{{ work_item.title }} {{ work_item.labels | join(', ') }}"
    assert template_problems(source, WORK_ITEM_FIELDS) == []
    [found] = template_problems("{{ work_item.titel }}", WORK_ITEM_FIELDS)
    assert found == "line 1: unknown variable work_item.titel"
    [found] = template_problems("{{ project.name }}", WORK_ITEM_FIELDS)
    assert found == "unknown variable project"


def test_value_is_inserted_as_plain_text() -> None:
    value = "<b> & {{ operation.id }} {% raw %}\n"
    assert render("{{ input.items }}\n", {"input": {"items": value}}) == f"{value}\n"


def test_absent_optional_value_is_reported_when_used() -> None:
    assert render("{{ input.note | default('-') }}", {"input": {}}) == "-"
    with pytest.raises(MandorError, match="note") as caught:
        render("{{ input.note }}", {"input": {}})
    assert caught.value.code is ErrorCode.PROMPT_CONTEXT_INCOMPLETE


def test_failure_while_rendering_does_not_quote_the_value() -> None:
    with pytest.raises(MandorError) as caught:
        render("{{ input.task.format_map(1) + 1 }}", {"input": {"task": "private {x}"}})
    assert caught.value.code is ErrorCode.PROMPT_TEMPLATE_INVALID
    assert "private" not in caught.value.message
