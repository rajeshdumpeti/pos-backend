"""Safe HTTP errors for Google sign-in, also used when Google confirms a deletion."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import _error_response
from app.domain.google_sign_in import (
    GoogleAccountMismatchError,
    GoogleCredentialInvalidError,
    GooglePasswordIncorrectError,
    GooglePasswordRequiredError,
    GooglePasswordTriesExceededError,
    GoogleSignInDisabledError,
    GoogleSignInError,
    GoogleSignUpRequiredError,
    GoogleUnavailableError,
)

# None of these is a 401: a refused Google proof says nothing about a POS session, so no app may
# sign the person out because of it.
_ERRORS: dict[type[GoogleSignInError], tuple[int, str, str]] = {
    GoogleSignInDisabledError: (
        404,
        "google_sign_in_not_enabled",
        "Google sign-in is not enabled",
    ),
    GoogleUnavailableError: (
        503,
        "dependency_unavailable",
        "A required dependency is unavailable",
    ),
    GoogleCredentialInvalidError: (
        400,
        "google_credential_invalid",
        "The Google sign-in could not be verified",
    ),
    GoogleSignUpRequiredError: (
        409,
        "google_sign_up_required",
        "No account uses this Google account yet",
    ),
    GooglePasswordRequiredError: (
        409,
        "google_password_required",
        "An account with this email already exists",
    ),
    GooglePasswordIncorrectError: (
        403,
        "google_password_incorrect",
        "Password is incorrect",
    ),
    GoogleAccountMismatchError: (
        403,
        "google_account_mismatch",
        "This is not the connected Google account",
    ),
}


def register_google_sign_in_errors(application: FastAPI) -> None:
    application.add_exception_handler(GoogleSignInError, _handle)


async def _handle(request: Request, error: GoogleSignInError) -> JSONResponse:
    if isinstance(error, GooglePasswordTriesExceededError):
        return _error_response(
            request,
            429,
            "rate_limited",
            "Please try again later",
            retry_after_seconds=error.retry_after_seconds,
        )
    status, code, message = _ERRORS.get(
        type(error), (500, "internal_server_error", "An unexpected error occurred")
    )
    return _error_response(request, status, code, message)
