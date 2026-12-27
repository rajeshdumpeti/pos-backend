"""Safe HTTP errors for Water. Kept apart from the shared handlers."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.errors import _error_response
from app.domain.water import (
    WaterDayClosedError,
    WaterDisabledError,
    WaterError,
    WaterUnavailableError,
    WaterValidationError,
)

_ERRORS: dict[type[WaterError], tuple[int, str, str]] = {
    WaterValidationError: (
        422,
        "request_validation_failed",
        "The request could not be validated",
    ),
    WaterDayClosedError: (409, "water_day_closed", "Only today can change"),
    WaterDisabledError: (404, "water_not_enabled", "Water is not enabled"),
    WaterUnavailableError: (
        503,
        "dependency_unavailable",
        "A required dependency is unavailable",
    ),
}


def register_water_errors(application: FastAPI) -> None:
    application.add_exception_handler(WaterError, _handle_water_error)


async def _handle_water_error(request: Request, error: WaterError) -> JSONResponse:
    code, name, message = _ERRORS.get(
        type(error), (500, "internal_server_error", "An unexpected error occurred")
    )
    return _error_response(request, code, name, message)
