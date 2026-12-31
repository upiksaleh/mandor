"""What `mandor.yaml` says about GitHub, under `plugins.settings.github`."""

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from mandor.sdk import ErrorCode, MandorError

SETTINGS = "plugins.settings.github"
API_VERSION = "2026-03-10"

Identity = str


class ActAs(BaseModel):
    """Who does what. A kind without an entry follows `default`, except for `push`."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    default: Identity = "bot"
    issue: Identity | None = None
    comment: Identity | None = None
    pull_request: Identity | None = None
    push: Identity = "user"

    @property
    def signed_in(self) -> set[str]:
        """Name every identity in use that has to sign in. A user needs nothing but git to push."""
        used = {found or self.default for found in (self.issue, self.comment, self.pull_request)}
        return used if self.push == "user" else used | {self.push}


class GitHubBotSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    client_id: Annotated[str, Field(min_length=1)]
    credential_ref: Annotated[str, Field(pattern=r"^(env|file)://.+$")]


class GitHubSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    client_id: Annotated[str, Field(min_length=1)] | None = None
    """Names a GitHub App. The credential is its private key then, and a token otherwise."""
    credential_ref: Annotated[str, Field(pattern=r"^(env|file)://.+$")] | None = Field(
        default=None, validate_default=True
    )
    act_as: ActAs = ActAs()
    bots: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")], GitHubBotSettings] = {}
    events: Literal["webhook", "poll"] = "webhook"
    """Whether GitHub sends what happens there, or mandor asks for it as the bot."""

    @field_validator("credential_ref")
    @classmethod
    def _is_there_for_an_app(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None and info.data.get("client_id"):
            raise ValueError("Field required, because client_id names a GitHub App")
        return value

    @field_validator("events")
    @classmethod
    def _can_ask(cls, value: str, info: ValidationInfo) -> str:
        if value == "poll" and not info.data.get("credential_ref"):
            raise ValueError("mandor can only ask GitHub with a credential_ref")
        return value

    @model_validator(mode="after")
    def _known_identities(self) -> "GitHubSettings":
        if self.bots.keys() & {"bot", "user", "user-bot"}:
            raise ValueError("bots: choose a name other than bot, user, or user-bot")
        for field, identity in self.act_as.model_dump().items():
            if identity is None:
                continue
            if identity not in {"bot", "user-bot", "user"} and identity not in self.bots:
                raise ValueError(f"act_as.{field}: unknown identity")
        return self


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
    problems: list[str] = []
    for problem in error.errors(include_url=False, include_context=False, include_input=False):
        message = (
            "unknown key"
            if problem["type"] == "extra_forbidden"
            else problem["msg"].removeprefix("Value error, ")
        )
        path = ".".join(str(part) for part in problem["loc"])
        if not path and message.startswith("act_as.") and ": " in message:
            path, message = message.split(": ", 1)
        problems.append(f"{path}: {message}")
    return problems


def no_actor(message: str) -> MandorError:
    return MandorError(ErrorCode.ACTOR_NOT_AVAILABLE, message)
