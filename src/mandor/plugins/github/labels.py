"""Labels of a repository: what a declaration may ask for, and what GitHub answers."""

import re
from collections.abc import Mapping
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from mandor.sdk import ObservedResource


def _color(value: object) -> str:
    # YAML turns digits without quotes into a number.
    if not isinstance(value, str) or not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
        raise ValueError('must be six hexadecimal digits in quotes and without #, like "1D76DB"')
    return value.lower()


def _description(value: object) -> object:
    if value is None:
        return ""
    # GitHub does the same, so without this the label would be different forever.
    return re.sub(r"\s*\n\s*", " ", value).strip() if isinstance(value, str) else value


class LabelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    color: Annotated[str, BeforeValidator(_color)] = ""
    description: Annotated[str, BeforeValidator(_description), Field(max_length=100)] = ""


class LabelAnswer(BaseModel):
    id: int
    color: str
    description: str | None
    archived_at: str | None = None

    def observed(self) -> ObservedResource:
        return ObservedResource(
            external_ref=str(self.id),
            spec={
                "color": self.color.lower(),
                "description": self.description or "",
                "archived": self.archived_at is not None,
            },
        )


def wanted_label(name: str, spec: Mapping[str, object]) -> dict[str, object]:
    """Return the declared fields the way `LabelAnswer.observed` does. The rest may be anything."""
    if name in (".", ".."):
        # In an address, these would stand for the repository itself.
        raise ValueError("name: GitHub cannot address a label with this name")
    if name != name.strip():
        raise ValueError("name: remove the spaces around it, because GitHub would do so too")
    # An archived label cannot be added to an issue, so it is as good as missing.
    return {**LabelSpec.model_validate(spec).model_dump(exclude_unset=True), "archived": False}
