"""What `mandor.yaml` says about GitHub, under `plugins.settings.github`."""

from collections.abc import Mapping
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mandor.sdk import ErrorCode, MandorError

SETTINGS = "plugins.settings.github"


class GitHubSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    client_id: Annotated[str, Field(min_length=1)] | None = None
    """Names a GitHub App. The credential is its private key then, and a token otherwise."""
    credential_ref: Annotated[str, Field(pattern=r"^(env|file)://.+$")]


def read_settings(settings: Mapping[str, object]) -> GitHubSettings:
    try:
        return GitHubSettings.model_validate(settings)
    except ValidationError as error:
        lines = "".join(f"\n  {SETTINGS}.{problem}" for problem in problems_of(error))
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"invalid settings of plugin github{lines}"
        ) from None


def problems_of(error: ValidationError) -> list[str]:
    """Describe each mistake by its key, never by the value, which may be a secret."""
    return [
        f"{'.'.join(str(part) for part in problem['loc'])}: "
        + (
            "unknown key"
            if problem["type"] == "extra_forbidden"
            else problem["msg"].removeprefix("Value error, ")
        )
        for problem in error.errors(include_url=False, include_context=False, include_input=False)
    ]
