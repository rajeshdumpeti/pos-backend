"""Review routes. Thin: authentication, the off switch and the contract."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import documented_errors
from app.api.review_schemas import (
    ChangeReviewDayRequest,
    ChangeReviewWeekRequest,
    LeaveOutRequest,
    ReviewTimezoneQuery,
    ReviewWeekResponse,
)
from app.api.routes.onboarding import require_completed_onboarding
from app.application.onboarding import OnboardingDependencyUnavailableError
from app.application.review import ReviewService
from app.application.session_lifecycle import AuthenticationRequiredError
from app.core import get_request_id
from app.domain.onboarding import OnboardingState
from app.domain.review import CODE, ReviewDisabledError, ReviewUnavailableError

PREFIX = "/api/v1/review"


def create_review_router(
    review: ReviewService | None, onboarding, sessions, *, enabled: bool
) -> APIRouter:
    router = APIRouter(tags=["Review"])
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

    def service(_state: State) -> ReviewService:
        # The off switch is checked after sign-in, so it tells strangers nothing.
        if not enabled:
            raise ReviewDisabledError("Review is not enabled")
        if review is None:
            raise ReviewUnavailableError("Review dependencies are unavailable")
        return review

    Service = Annotated[ReviewService, Depends(service)]
    errors = documented_errors(401, 403, 404, 422, 500, 503)

    @router.get(
        PREFIX + "/weeks/{week_start}",
        operation_id="get_review_week",
        response_model=ReviewWeekResponse,
        responses=errors,
        summary="Read the facts and the answers of one week",
        description=(
            "Review contract 1.0. A week starts on Monday and has begun. The timezone "
            "decides what today is and on which day something was finished. Facts only: "
            "the app decides the words. A day without a record is left out, never zero. "
            "Workouts come from the Workout endpoints."
        ),
    )
    def get_week(
        week_start: date,
        request: Request,
        query: Annotated[ReviewTimezoneQuery, Query()],
        state: State,
        review: Service,
    ) -> ReviewWeekResponse:
        return ReviewWeekResponse.build(
            review.week(
                state.user_account_id,
                week_start,
                query.timezone,
                get_request_id(request),
            )
        )

    @router.patch(
        PREFIX + "/weeks/{week_start}",
        operation_id="change_review_week",
        response_model=ReviewWeekResponse,
        responses=errors,
        summary="Save answers for one week",
        description=(
            "Only the fields that are sent change; null takes an answer back. This "
            "never changes the plan: the app moves the task first and then says which "
            "one it was, so that move does not count as put off again."
        ),
    )
    def change_week(
        week_start: date,
        payload: ChangeReviewWeekRequest,
        request: Request,
        state: State,
        review: Service,
    ) -> ReviewWeekResponse:
        return ReviewWeekResponse.build(
            review.change_week(
                state.user_account_id,
                week_start,
                payload.changes(),
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.patch(
        PREFIX + "/days/{local_date}",
        operation_id="change_review_day",
        response_model=ReviewWeekResponse,
        responses=errors,
        summary="Save the evening answer of one day",
        description="Today or up to 31 days back. Answers with the week of that day.",
    )
    def change_day(
        local_date: date,
        payload: ChangeReviewDayRequest,
        request: Request,
        state: State,
        review: Service,
    ) -> ReviewWeekResponse:
        return ReviewWeekResponse.build(
            review.change_day(
                state.user_account_id,
                local_date,
                payload.model_dump(exclude={"timezone"}, exclude_unset=True),
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.put(
        PREFIX + "/observations/{code}",
        operation_id="leave_out_review_observation",
        response_model=ReviewWeekResponse,
        responses=errors,
        summary="Say that an observation is not right, or bring it back",
    )
    def leave_out(
        code: Annotated[str, Path(pattern=f"^{CODE.pattern}$")],
        payload: LeaveOutRequest,
        request: Request,
        state: State,
        review: Service,
    ) -> ReviewWeekResponse:
        return ReviewWeekResponse.build(
            review.leave_out(
                state.user_account_id,
                code,
                payload.is_left_out,
                payload.week_start,
                payload.timezone,
                get_request_id(request),
            )
        )

    return router
