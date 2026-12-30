"""Safe HTTP errors for Food. Kept apart from the shared handlers."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import _error_response
from app.domain.food import (
    FoodConflictError,
    FoodDisabledError,
    FoodError,
    FoodGoalsMissingError,
    FoodLimitError,
    FoodNotFoundError,
    FoodUnavailableError,
    FoodValidationError,
)

_ERRORS: dict[type[FoodError], tuple[int, str, str]] = {
    FoodValidationError: (
        422,
        "request_validation_failed",
        "The request could not be validated",
    ),
    FoodNotFoundError: (404, "food_entry_not_found", "This food is not there any more"),
    FoodConflictError: (409, "food_conflict", "This food could not be saved"),
    FoodLimitError: (409, "food_limit_reached", "The most POS keeps is reached"),
    FoodGoalsMissingError: (409, "food_goals_missing", "Set your goals first"),
    FoodDisabledError: (404, "food_not_enabled", "Food is not enabled"),
    FoodUnavailableError: (
        503,
        "dependency_unavailable",
        "A required dependency is unavailable",
    ),
}


def register_food_errors(application: FastAPI) -> None:
    application.add_exception_handler(FoodError, _handle_food_error)


async def _handle_food_error(request: Request, error: FoodError) -> JSONResponse:
    code, name, message = _ERRORS.get(
        type(error), (500, "internal_server_error", "An unexpected error occurred")
    )
    return _error_response(request, code, name, message)
