from typing import Literal

from pydantic import Field, ValidationError

from mandor.config.models import Section, Text, problems_of
from mandor.core.agents.model import AgentManifest
from mandor.sdk.errors import ErrorCode, MandorError


class ManifestEntry(Section):
    protocol_version: Literal[1]
    client: Text
    models: tuple[Text, ...] = ()
    reasoning_efforts: tuple[Text, ...] = ()
    cloud: bool = False
    runners: tuple[Text, ...] = ()
    environment: dict[str, str] = Field(default_factory=dict)
    default_project: Text | None = None


MANIFEST_SCHEMA = ManifestEntry.model_json_schema()
"""For whoever has to write a manifest."""


def parse_manifest(content: bytes) -> AgentManifest:
    try:
        entry = ManifestEntry.model_validate_json(content)
    except ValidationError as error:
        problems = problems_of(error)
        lines = "".join(f"\n  {problem['path']}: {problem['message']}" for problem in problems)
        raise MandorError(
            ErrorCode.CLIENT_UPDATE_REQUIRED,
            f"the manifest does not match protocol version 1{lines}",
            details={"errors": problems},
        ) from None
    return AgentManifest(**entry.model_dump())
