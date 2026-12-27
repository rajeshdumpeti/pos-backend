"""Safe HTTP errors for Programs. Kept apart from the shared handlers."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import _error_response
from app.domain.programs import (
    ProgramAlreadyActiveError,
    ProgramConflictError,
    ProgramError,
    ProgramIdempotencyConflictError,
    ProgramNotFoundError,
    ProgramsDisabledError,
    ProgramStateError,
    ProgramUnavailableError,
    ProgramValidationError,
)

_ERRORS: dict[type[ProgramError], tuple[int, str, str]] = {
    ProgramValidationError: (
        422,
        "request_validation_failed",
        "The request could not be validated",
    ),
    ProgramNotFoundError: (404, "program_not_found", "Program not found"),
    ProgramsDisabledError: (404, "programs_not_enabled", "Programs is not enabled"),
    ProgramConflictError: (
        409,
        "program_version_conflict",
        "Program version conflicts",
    ),
    ProgramStateError: (
        409,
        "program_state_conflict",
        "The program cannot do this now",
    ),
    ProgramAlreadyActiveError: (
        409,
        "program_already_active",
        "A program is already active",
    ),
    ProgramIdempotencyConflictError: (
        409,
        "program_idempotency_conflict",
        "Idempotency key conflicts",
    ),
    ProgramUnavailableError: (
        503,
        "dependency_unavailable",
        "A required dependency is unavailable",
    ),
}


def register_program_errors(application: FastAPI) -> None:
    application.add_exception_handler(ProgramError, _handle_program_error)


async def _handle_program_error(request: Request, error: ProgramError) -> JSONResponse:
    code, name, message = _ERRORS.get(
        type(error), (500, "internal_server_error", "An unexpected error occurred")
    )
    return _error_response(request, code, name, message)
