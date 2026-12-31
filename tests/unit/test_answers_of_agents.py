"""Which answers fit a schema, and which schemas mandor can check."""

import json
from pathlib import Path
from typing import Any

import pytest

import mandor
from mandor.core.turns.answers import read_answer, schema_problems

REVIEW = json.loads((Path(mandor.__file__).parent / "config/schemas/review.json").read_text())
FINDING = {"file": "app.py", "line": 3, "severity": "high", "text": "It fails."}
FINE = {"verdict": "request_changes", "summary": "Almost.", "findings": [FINDING]}


def test_review_that_fits_is_read() -> None:
    assert read_answer(json.dumps(FINE), REVIEW) == (FINE, [])
    whole_file = {**FINE, "findings": [{**FINDING, "line": None}]}
    assert read_answer(json.dumps(whole_file), REVIEW) == (whole_file, [])


@pytest.mark.parametrize(
    ("answer", "problems"),
    [
        ("Looks good to me.", ["it is not JSON"]),
        ("```json\n{}\n```", ["it is not JSON"]),
        ("[]", ["the answer must be object"]),
        ("{}", ["the answer.verdict is missing", "the answer.summary is missing",
                "the answer.findings is missing"]),
        ({**FINE, "verdict": "approved"},
         ['the answer.verdict must be one of ["approve", "request_changes"]']),
        ({**FINE, "verdict": True}, ["the answer.verdict must be string"]),
        ({**FINE, "score": 1}, ["the answer.score is not a known field"]),
        ({**FINE, "findings": [FINDING, {**FINDING, "line": "3"}]},
         ["the answer.findings.1.line must be integer or null"]),
        # In Python, true is a number.
        ({**FINE, "findings": [{**FINDING, "line": True}]},
         ["the answer.findings.0.line must be integer or null"]),
    ],
)  # fmt: skip
def test_every_mistake_of_an_answer_is_named(answer: Any, problems: list[str]) -> None:
    text = answer if isinstance(answer, str) else json.dumps(answer)
    assert read_answer(text, REVIEW)[1] == problems


@pytest.mark.parametrize(
    ("schema", "problem"),
    [
        ([], "the schema must be an object"),
        ({}, "the schema: type must be one of object, array, string"),
        ({"type": "text"}, "the schema: type must be one of"),
        ({"type": "object", "oneOf": []}, "the schema: oneOf is not supported"),
        ({"type": "object", "properties": []}, "the schema: properties must be an object"),
        ({"type": "object", "additionalProperties": {}},
         "the schema: additionalProperties must be true or false"),
        ({"type": "object", "required": ["a"]},
         "the schema: a is required, but not among the properties"),
        ({"type": "object", "properties": {"a": {"type": "string", "pattern": "x"}}},
         "the schema.a: pattern is not supported"),
        ({"type": "array", "items": {"type": "number", "minimum": 1}},
         "the schema.items: minimum is not supported"),
    ],
)  # fmt: skip
def test_schema_that_cannot_be_checked_is_refused(schema: Any, problem: str) -> None:
    [found] = schema_problems(schema)
    assert found.startswith(problem)


def test_schema_of_mandor_is_one_of_those_it_knows() -> None:
    assert list(schema_problems(REVIEW)) == []
