"""Water routes. Thin: authentication, the off switch and the contract."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import documented_errors
from app.api.routes.onboarding import require_completed_onboarding
from app.api.water_schemas import (
    SetWaterDayRequest,
    WaterResponse,
    WaterTimezoneQuery,
)
from app.application.onboarding import OnboardingDependencyUnavailableError
from app.application.session_lifecycle import AuthenticationRequiredError
from app.application.water import WaterService
from app.core import get_request_id
from app.domain.onboarding import OnboardingState
from app.domain.water import WaterDisabledError, WaterUnavailableError

PREFIX = "/api/v1/water"


def create_water_router(
    water: WaterService | None, onboarding, sessions, *, enabled: bool
) -> APIRouter:
    router = APIRouter(tags=["Water"])
    if onboarding is not None and sessions is not None:
        gate = require_completed_onboarding(onboarding, sessions)
    else:
        bearer = HTTPBearer(auto_error=False)

        def gate(
            request: Request,
            credentials: HTTPAuthorizationCredentials | None = Security(bearer),
        ) -> OnboardingState:
            if credentials is None:
                raise AuthenticationRequiredError("Authentication is required")
            raise OnboardingDependencyUnavailableError(
                "Product dependencies are unavailable"
            )

    State = Annotated[OnboardingState, Depends(gate)]

    def service(_state: State) -> WaterService:
        # The off switch is checked after sign-in, so it tells strangers nothing.
        if not enabled:
            raise WaterDisabledError("Water is not enabled")
        if water is None:
            raise WaterUnavailableError("Water dependencies are unavailable")
        return water

    Service = Annotated[WaterService, Depends(service)]

    @router.get(
        PREFIX,
        operation_id="get_water",
        response_model=WaterResponse,
        responses=documented_errors(401, 403, 404, 422, 500, 503),
        summary="Read today's glasses and the last 7 days",
        description=(
            "Water contract 1.0. The timezone decides what today is. Days are oldest "
            "first and the last one is today."
        ),
    )
    def get(
        request: Request,
        query: Annotated[WaterTimezoneQuery, Query()],
        state: State,
        water: Service,
    ) -> WaterResponse:
        return WaterResponse.build(
            water.get(state.user_account_id, query.timezone, get_request_id(request))
        )

    @router.put(
        PREFIX + "/days/{local_date}",
        operation_id="set_water_day",
        response_model=WaterResponse,
        responses=documented_errors(401, 403, 404, 409, 422, 500, 503),
        summary="Replace today's full glasses",
        description=(
            "Send every glass that is full. Repeating a request is safe. Any day "
            "other than today answers 409 water_day_closed, unless is_correction says "
            "that the person corrects a past day on purpose."
        ),
    )
    def set_day(
        local_date: date,
        payload: SetWaterDayRequest,
        request: Request,
        state: State,
        water: Service,
    ) -> WaterResponse:
        return WaterResponse.build(
            water.set_day(
                state.user_account_id,
                local_date,
                payload.filled_glasses,
                payload.timezone,
                get_request_id(request),
                is_correction=payload.is_correction,
            )
        )

    return router
