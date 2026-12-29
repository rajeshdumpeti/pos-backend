"""Workout routes. Thin: authentication, the off switch and the contract."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import documented_errors
from app.api.routes.onboarding import require_completed_onboarding
from app.api.workout_schemas import (
    ChangeDaysRequest,
    DeletePlanQuery,
    SaveDaySetupRequest,
    SaveNextTargetRequest,
    SavePlanRequest,
    SaveRestNoteRequest,
    SaveWorkoutRequest,
    WorkoutHistoryQuery,
    WorkoutHistoryResponse,
    WorkoutOverviewResponse,
    WorkoutResponse,
    WorkoutTimezoneQuery,
)
from app.application.onboarding import OnboardingDependencyUnavailableError
from app.application.session_lifecycle import AuthenticationRequiredError
from app.application.workouts import WorkoutService
from app.core import get_request_id
from app.domain.onboarding import OnboardingState
from app.domain.workouts import WorkoutDisabledError, WorkoutUnavailableError

PREFIX = "/api/v1/workout"


def create_workouts_router(
    workouts: WorkoutService | None, onboarding, sessions, *, enabled: bool
) -> APIRouter:
    router = APIRouter(tags=["Workout"])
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

    def service(_state: State) -> WorkoutService:
        # The off switch is checked after sign-in, so it tells strangers nothing.
        if not enabled:
            raise WorkoutDisabledError("Workout is not enabled")
        if workouts is None:
            raise WorkoutUnavailableError("Workout dependencies are unavailable")
        return workouts

    Service = Annotated[WorkoutService, Depends(service)]
    TimezoneQuery = Annotated[WorkoutTimezoneQuery, Query()]
    ExerciseKey = Annotated[str, Path(max_length=64, pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    reads = documented_errors(401, 403, 404, 422, 500, 503)
    writes = documented_errors(401, 403, 404, 409, 422, 500, 503)

    @router.get(
        PREFIX,
        operation_id="get_workout_overview",
        response_model=WorkoutOverviewResponse,
        responses=reads,
        summary="Read the plan, recent workouts and choices about days",
        description=(
            "Workout contract 1.0. Facts only: the app works out the next session and the "
            "next step from them, so it can also do that without a signal."
        ),
    )
    def overview(
        request: Request, query: TimezoneQuery, state: State, workouts: Service
    ) -> WorkoutOverviewResponse:
        return WorkoutOverviewResponse.build(
            workouts.overview(
                state.user_account_id, query.timezone, get_request_id(request)
            )
        )

    @router.put(
        PREFIX + "/plan",
        operation_id="save_workout_plan",
        response_model=WorkoutOverviewResponse,
        responses=writes,
        summary="Create, change or start over with the plan",
        description=(
            "Sessions left out are removed. Finished workouts never change. Sending the "
            "same plan again is safe, also when the first answer was lost."
        ),
    )
    def save_plan(
        payload: SavePlanRequest, request: Request, state: State, workouts: Service
    ) -> WorkoutOverviewResponse:
        return WorkoutOverviewResponse.build(
            workouts.save_plan(
                state.user_account_id,
                payload.intent(),
                expected_version=payload.expected_version,
                start_over=payload.start_over,
                timezone=payload.timezone,
                request_id=get_request_id(request),
            )
        )

    @router.delete(
        PREFIX + "/plan",
        operation_id="delete_workout_plan",
        response_model=WorkoutOverviewResponse,
        responses=writes,
        summary="Delete the plan and keep the finished workouts",
    )
    def delete_plan(
        request: Request,
        query: Annotated[DeletePlanQuery, Query()],
        state: State,
        workouts: Service,
    ) -> WorkoutOverviewResponse:
        return WorkoutOverviewResponse.build(
            workouts.delete_plan(
                state.user_account_id,
                query.expected_version,
                query.timezone,
                get_request_id(request),
            )
        )

    @router.get(
        PREFIX + "/workouts",
        operation_id="list_workouts",
        response_model=WorkoutHistoryResponse,
        responses=reads,
        summary="Read finished workouts, newest first",
    )
    def history(
        request: Request,
        query: Annotated[WorkoutHistoryQuery, Query()],
        state: State,
        workouts: Service,
    ) -> WorkoutHistoryResponse:
        return WorkoutHistoryResponse.build(
            workouts.history(
                state.user_account_id,
                query.limit,
                query.cursor,
                get_request_id(request),
            )
        )

    @router.get(
        PREFIX + "/workouts/{workout_id}",
        operation_id="get_workout",
        response_model=WorkoutResponse,
        responses=reads,
    )
    def get(
        workout_id: UUID, request: Request, state: State, workouts: Service
    ) -> WorkoutResponse:
        return WorkoutResponse.build(
            workouts.get(state.user_account_id, workout_id, get_request_id(request))
        )

    @router.put(
        PREFIX + "/workouts/{workout_id}",
        operation_id="save_workout",
        response_model=WorkoutResponse,
        responses=writes,
        summary="Save a finished workout, or correct one",
        description=(
            "The phone chooses the ID, so it can keep a workout without a signal and send "
            "it again later. The same workout sent twice is stored once."
        ),
    )
    def save(
        workout_id: UUID,
        payload: SaveWorkoutRequest,
        request: Request,
        state: State,
        workouts: Service,
    ) -> WorkoutResponse:
        return WorkoutResponse.build(
            workouts.save_workout(
                state.user_account_id,
                workout_id,
                payload.intent(),
                expected_version=payload.expected_version,
                timezone=payload.timezone,
                request_id=get_request_id(request),
            )
        )

    @router.delete(
        PREFIX + "/workouts/{workout_id}",
        status_code=204,
        operation_id="delete_workout",
        responses=reads,
        response_class=Response,
    )
    def delete(
        workout_id: UUID, request: Request, state: State, workouts: Service
    ) -> Response:
        workouts.delete_workout(
            state.user_account_id, workout_id, get_request_id(request)
        )
        return Response(status_code=204)

    @router.patch(
        PREFIX + "/days",
        operation_id="change_workout_days",
        response_model=WorkoutOverviewResponse,
        responses=writes,
        summary="Move, add or skip training days",
        description="All changes are saved together or not at all.",
    )
    def change_days(
        payload: ChangeDaysRequest, request: Request, state: State, workouts: Service
    ) -> WorkoutOverviewResponse:
        return WorkoutOverviewResponse.build(
            workouts.change_days(
                state.user_account_id,
                payload.day_changes(),
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.put(
        PREFIX + "/days/{local_date}/rest-note",
        operation_id="save_workout_rest_note",
        response_model=WorkoutOverviewResponse,
        responses=reads,
        summary="Save how the body feels on a rest day",
        description="Without a feeling and a note, the entry is removed.",
    )
    def save_rest_note(
        local_date: date,
        payload: SaveRestNoteRequest,
        request: Request,
        state: State,
        workouts: Service,
    ) -> WorkoutOverviewResponse:
        return WorkoutOverviewResponse.build(
            workouts.save_rest_note(
                state.user_account_id,
                local_date,
                payload.feeling,
                payload.note,
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.put(
        PREFIX + "/days/{local_date}/setup",
        operation_id="save_workout_day_setup",
        response_model=WorkoutOverviewResponse,
        responses=writes,
        summary="Prepare one day: when, which session and other exercises",
        description=(
            "Replaces what was prepared for this day, up to one week ahead. The plan does "
            "not change. Without a session, a time and exercises, the setup is removed."
        ),
    )
    def save_day_setup(
        local_date: date,
        payload: SaveDaySetupRequest,
        request: Request,
        state: State,
        workouts: Service,
    ) -> WorkoutOverviewResponse:
        return WorkoutOverviewResponse.build(
            workouts.save_day_setup(
                state.user_account_id,
                local_date,
                payload.intent(),
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.put(
        PREFIX + "/next-targets/{exercise_key}",
        operation_id="save_workout_next_target",
        response_model=WorkoutOverviewResponse,
        responses=reads,
        summary="Choose the next target instead of the coach's",
    )
    def save_next_target(
        exercise_key: ExerciseKey,
        payload: SaveNextTargetRequest,
        request: Request,
        state: State,
        workouts: Service,
    ) -> WorkoutOverviewResponse:
        return WorkoutOverviewResponse.build(
            workouts.save_next_target(
                state.user_account_id,
                exercise_key,
                payload.target_amount,
                payload.load_grams,
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.delete(
        PREFIX + "/next-targets/{exercise_key}",
        operation_id="delete_workout_next_target",
        response_model=WorkoutOverviewResponse,
        responses=reads,
        summary="Go back to the coach's next target",
    )
    def delete_next_target(
        exercise_key: ExerciseKey,
        request: Request,
        query: TimezoneQuery,
        state: State,
        workouts: Service,
    ) -> WorkoutOverviewResponse:
        return WorkoutOverviewResponse.build(
            workouts.delete_next_target(
                state.user_account_id,
                exercise_key,
                query.timezone,
                get_request_id(request),
            )
        )

    return router
