"""Safe HTTP errors for Review. Kept apart from the shared handlers."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import _error_response
from app.domain.review import (
    ReviewDisabledError,
    ReviewError,
    ReviewUnavailableError,
    ReviewValidationError,
)

_ERRORS: dict[type[ReviewError], tuple[int, str, str]] = {
    ReviewValidationError: (
        422,
        "request_validation_failed",
        "The request could not be validated",
    ),
    ReviewDisabledError: (404, "review_not_enabled", "Review is not enabled"),
    ReviewUnavailableError: (
        503,
        "dependency_unavailable",
        "A required dependency is unavailable",
    ),
}


def register_review_errors(application: FastAPI) -> None:
    application.add_exception_handler(ReviewError, _handle_review_error)


async def _handle_review_error(request: Request, error: ReviewError) -> JSONResponse:
    code, name, message = _ERRORS.get(
        type(error), (500, "internal_server_error", "An unexpected error occurred")
    )
    return _error_response(request, code, name, message)
