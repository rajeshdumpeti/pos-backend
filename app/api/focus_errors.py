"""Safe HTTP errors for Focus. Kept apart from the shared handlers."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import _error_response
from app.domain.focus import (
    FocusConflictError,
    FocusDisabledError,
    FocusError,
    FocusLimitError,
    FocusNotFoundError,
    FocusUnavailableError,
    FocusValidationError,
)

_ERRORS: dict[type[FocusError], tuple[int, str, str]] = {
    FocusValidationError: (
        422,
        "request_validation_failed",
        "The request could not be validated",
    ),
    FocusNotFoundError: (404, "focus_round_not_found", "Round not found"),
    FocusDisabledError: (404, "focus_not_enabled", "Focus is not enabled"),
    FocusConflictError: (409, "focus_round_conflict", "This ID is already used"),
    FocusLimitError: (409, "focus_day_full", "This day already has the most rounds"),
    FocusUnavailableError: (
        503,
        "dependency_unavailable",
        "A required dependency is unavailable",
    ),
}


def register_focus_errors(application: FastAPI) -> None:
    application.add_exception_handler(FocusError, _handle_focus_error)


async def _handle_focus_error(request: Request, error: FocusError) -> JSONResponse:
    code, name, message = _ERRORS.get(
        type(error), (500, "internal_server_error", "An unexpected error occurred")
    )
    return _error_response(request, code, name, message)
