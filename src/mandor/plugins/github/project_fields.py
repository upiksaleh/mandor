"""Fields of GitHub Projects. So far, mandor can only check a declaration."""

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict

from mandor.sdk import ObservedResource


class FieldSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    data_type: Literal["text", "number", "date"]
    """The types that need no further settings."""


class FieldAnswer(BaseModel):
    id: int
    data_type: str

    def observed(self) -> ObservedResource:
        return ObservedResource(external_ref=str(self.id), spec={"data_type": self.data_type})


def wanted_field(name: str, spec: Mapping[str, object]) -> dict[str, object]:
    return FieldSpec.model_validate(spec).model_dump()
