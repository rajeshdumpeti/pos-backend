"""Focus routes. Thin: authentication, the off switch and the contract."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import documented_errors
from app.api.focus_schemas import (
    FocusResponse,
    FocusTimezoneQuery,
    SaveFocusRoundRequest,
)
from app.api.routes.onboarding import require_completed_onboarding
from app.application.focus import FocusService
from app.application.onboarding import OnboardingDependencyUnavailableError
from app.application.session_lifecycle import AuthenticationRequiredError
from app.core import get_request_id
from app.domain.focus import FocusDisabledError, FocusUnavailableError
from app.domain.onboarding import OnboardingState

PREFIX = "/api/v1/focus"


def create_focus_router(
    focus: FocusService | None, onboarding, sessions, *, enabled: bool
) -> APIRouter:
    router = APIRouter(tags=["Focus"])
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

    def service(_state: State) -> FocusService:
        # The off switch is checked after sign-in, so it tells strangers nothing.
        if not enabled:
            raise FocusDisabledError("Focus is not enabled")
        if focus is None:
            raise FocusUnavailableError("Focus dependencies are unavailable")
        return focus

    Service = Annotated[FocusService, Depends(service)]
    TimezoneQuery = Annotated[FocusTimezoneQuery, Query()]

    @router.get(
        PREFIX,
        operation_id="get_focus",
        response_model=FocusResponse,
        responses=documented_errors(401, 403, 404, 422, 500, 503),
        summary="Read today's focus time and the last 7 days",
        description=(
            "Focus contract 1.0. The timezone decides what today is. Days are oldest "
            "first and the last one is today. Rounds are today's, the newest first."
        ),
    )
    def get(
        request: Request, query: TimezoneQuery, state: State, focus: Service
    ) -> FocusResponse:
        return FocusResponse.build(
            focus.get(state.user_account_id, query.timezone, get_request_id(request))
        )

    @router.put(
        PREFIX + "/rounds/{round_id}",
        operation_id="save_focus_round",
        response_model=FocusResponse,
        responses=documented_errors(401, 403, 404, 409, 422, 500, 503),
        summary="Save a finished round, or correct one",
        description=(
            "The phone chooses the ID, so the same round sent twice is stored once. "
            "Focus time never marks a plan item as done."
        ),
    )
    def save(
        round_id: UUID,
        payload: SaveFocusRoundRequest,
        request: Request,
        state: State,
        focus: Service,
    ) -> FocusResponse:
        return FocusResponse.build(
            focus.save(
                state.user_account_id,
                round_id,
                payload.intent(),
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.delete(
        PREFIX + "/rounds/{round_id}",
        operation_id="delete_focus_round",
        response_model=FocusResponse,
        responses=documented_errors(401, 403, 404, 422, 500, 503),
        summary="Delete one round",
    )
    def delete(
        round_id: UUID,
        request: Request,
        query: TimezoneQuery,
        state: State,
        focus: Service,
    ) -> FocusResponse:
        return FocusResponse.build(
            focus.delete(
                state.user_account_id,
                round_id,
                query.timezone,
                get_request_id(request),
            )
        )

    return router
