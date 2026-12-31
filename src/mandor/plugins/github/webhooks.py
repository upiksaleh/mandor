"""The envelope of a webhook. What is in it only counts once GitHub has signed it."""

import hashlib
import hmac
from collections.abc import Mapping

from pydantic import BaseModel, ValidationError

from mandor.sdk import ErrorCode, MandorError

SECRET = "MANDOR_GITHUB_WEBHOOK_SECRET"


def require_genuine(secret: str, headers: Mapping[str, str], body: bytes) -> None:
    signature = headers.get("x-hub-signature-256", "")
    expected = f"sha256={hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}"
    # Compared as bytes, because a header may hold characters that strings refuse here.
    is_genuine = hmac.compare_digest(signature.encode(), expected.encode())
    # Without a secret anybody could sign.
    if not (is_genuine and secret):
        raise MandorError(
            ErrorCode.AUTHENTICATION_REQUIRED,
            "X-Hub-Signature-256 does not match the body and the secret of the webhook",
        )


def delivery_of(headers: Mapping[str, str]) -> str:
    delivery = headers.get("x-github-delivery")
    if not delivery:
        raise _invalid("the header X-GitHub-Delivery is missing")
    return delivery


def parse[Payload: BaseModel](model: type[Payload], body: bytes) -> Payload:
    try:
        return model.model_validate_json(body)
    except ValidationError as error:
        [problem, *_] = error.errors(include_url=False, include_context=False, include_input=False)
        if problem["type"] == "json_invalid":
            raise _invalid(
                "the body is not JSON; set the content type of the webhook to application/json"
            ) from None
        where = ".".join(str(part) for part in problem["loc"])
        raise _invalid(f"{where or 'the body'}: {problem['msg']}") from None


def _invalid(reason: str) -> MandorError:
    return MandorError(ErrorCode.EVENT_INVALID, f"cannot read the webhook: {reason}")
