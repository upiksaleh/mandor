"""What an error looks like to whoever asked over HTTP."""

from starlette.responses import JSONResponse

from mandor.sdk.errors import ErrorCode, MandorError

_STATUS = {
    ErrorCode.CLIENT_UPDATE_REQUIRED: 400,
    ErrorCode.EVENT_INVALID: 400,
    ErrorCode.PROJECT_CONTEXT_REQUIRED: 400,
    ErrorCode.AUTHENTICATION_REQUIRED: 401,
    ErrorCode.PROJECT_ACCESS_DENIED: 403,
    ErrorCode.OPERATION_NOT_FOUND: 404,
    ErrorCode.PROJECT_NOT_FOUND: 404,
}


def describe(error: MandorError, correlation_id: str) -> dict[str, object]:
    return {
        "code": error.code,
        "message": error.message,
        "details": error.details,
        "retryable": error.retryable,
        "correlation_id": correlation_id,
    }


def answer_with(
    error: MandorError, correlation_id: str, *, status: int | None = None
) -> JSONResponse:
    return JSONResponse(describe(error, correlation_id), status or _STATUS.get(error.code, 500))
