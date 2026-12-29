import pytest

from mandor.application.prompts.inputs import read_inputs
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.workflows.model import InputField, InputType

FIELDS = (
    InputField("task", InputType.STRING, required=True),
    InputField("count", InputType.NUMBER, required=False),
    InputField("draft", InputType.BOOLEAN, required=False),
)


def test_text_is_converted_to_the_declared_type() -> None:
    given = {"task": "5", "count": "5", "draft": "false"}
    assert read_inputs(FIELDS, given) == {"task": "5", "count": 5, "draft": False}
    assert read_inputs(FIELDS, {"task": "", "count": "-1.5"}) == {"task": "", "count": -1.5}


@pytest.mark.parametrize(
    ("given", "fields"),
    [
        ({}, ["task"]),
        ({"task": "x", "tusk": "y"}, ["tusk"]),
        ({"task": "x", "count": "private"}, ["count"]),
        ({"task": "x", "count": "true"}, ["count"]),
        ({"task": "x", "count": "NaN"}, ["count"]),
        ({"task": "x", "count": "1e999"}, ["count"]),
        ({"task": "x", "draft": "1"}, ["draft"]),
        ({"draft": "yes"}, ["task", "draft"]),
    ],
)
def test_every_wrong_input_is_named(given: dict[str, str], fields: list[str]) -> None:
    with pytest.raises(MandorError) as caught:
        read_inputs(FIELDS, given)
    assert caught.value.code is ErrorCode.PROMPT_CONTEXT_INCOMPLETE
    assert caught.value.details["fields"] == fields
    assert all(field in caught.value.message for field in fields)
    assert "private" not in caught.value.message
