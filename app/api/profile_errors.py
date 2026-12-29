"""Safe HTTP errors for Profile. Kept apart from the shared handlers."""

import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import _error_response
from app.domain.profile import (
    NewPasswordRejectedError,
    PasswordIncorrectError,
    PasswordTriesExceededError,
    ProfileDisabledError,
    ProfileError,
    ProfileUnavailableError,
    ProfileValidationError,
)

_ERRORS: dict[type[ProfileError], tuple[int, str, str]] = {
    ProfileValidationError: (
        422,
        "request_validation_failed",
        "The request could not be validated",
    ),
    ProfileDisabledError: (404, "profile_not_enabled", "Profile is not enabled"),
    ProfileUnavailableError: (
        503,
        "dependency_unavailable",
        "A required dependency is unavailable",
    ),
    NewPasswordRejectedError: (400, "password_rejected", "Password was rejected"),
}


def register_profile_errors(application: FastAPI) -> None:
    application.add_exception_handler(ProfileError, _handle_profile_error)


async def _handle_profile_error(request: Request, error: ProfileError) -> JSONResponse:
    if isinstance(error, PasswordTriesExceededError):
        return _error_response(
            request,
            429,
            "password_tries_exceeded",
            "Password tries were exceeded",
            retry_after_seconds=error.retry_after_seconds,
        )
    if isinstance(error, PasswordIncorrectError):
        # 403 and not 401: the session is fine, so no app may sign the person out.
        response = _error_response(
            request, 403, "password_incorrect", "Password is incorrect"
        )
        content = json.loads(response.body)
        return JSONResponse(
            {**content, "tries_left": error.tries_left},
            status_code=response.status_code,
            headers={
                name: value
                for name, value in response.headers.items()
                if name not in ("content-length", "content-type")
            },
        )
    code, name, message = _ERRORS.get(
        type(error), (500, "internal_server_error", "An unexpected error occurred")
    )
    return _error_response(request, code, name, message)
