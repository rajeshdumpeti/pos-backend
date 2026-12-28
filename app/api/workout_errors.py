"""Safe HTTP errors for Workout. Kept apart from the shared handlers."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import _error_response
from app.domain.workouts import (
    WorkoutConflictError,
    WorkoutDisabledError,
    WorkoutError,
    WorkoutLimitError,
    WorkoutNotFoundError,
    WorkoutPlanNotFoundError,
    WorkoutUnavailableError,
    WorkoutValidationError,
)

_ERRORS: dict[type[WorkoutError], tuple[int, str, str]] = {
    WorkoutValidationError: (
        422,
        "request_validation_failed",
        "The request could not be validated",
    ),
    WorkoutNotFoundError: (404, "workout_not_found", "Workout not found"),
    WorkoutPlanNotFoundError: (404, "workout_plan_not_found", "Plan not found"),
    WorkoutDisabledError: (404, "workout_not_enabled", "Workout is not enabled"),
    WorkoutConflictError: (
        409,
        "workout_version_conflict",
        "It changed since it was read",
    ),
    WorkoutLimitError: (
        409,
        "workout_day_full",
        "This day already has the most workouts",
    ),
    WorkoutUnavailableError: (
        503,
        "dependency_unavailable",
        "A required dependency is unavailable",
    ),
}


def register_workout_errors(application: FastAPI) -> None:
    application.add_exception_handler(WorkoutError, _handle_workout_error)


async def _handle_workout_error(request: Request, error: WorkoutError) -> JSONResponse:
    code, name, message = _ERRORS.get(
        type(error), (500, "internal_server_error", "An unexpected error occurred")
    )
    return _error_response(request, code, name, message)
