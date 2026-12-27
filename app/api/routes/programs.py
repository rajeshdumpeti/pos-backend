"""Programs routes. Thin: authentication, the off switch and the contract."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    Path,
    Query,
    Request,
    Response,
    Security,
)
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import documented_errors
from app.api.program_schemas import (
    CreateProgramRequest,
    EditProgramRequest,
    LogDayRequest,
    ProgramActionRequest,
    ProgramResponse,
    ProgramsOverviewResponse,
    ProgramsTimezoneQuery,
    WeekResponse,
)
from app.api.routes.onboarding import require_completed_onboarding
from app.application.onboarding import OnboardingDependencyUnavailableError
from app.application.programs import ProgramService
from app.application.session_lifecycle import AuthenticationRequiredError
from app.core import get_request_id
from app.domain.onboarding import OnboardingState
from app.domain.programs import ProgramsDisabledError, ProgramUnavailableError

PREFIX = "/api/v1/programs"


def create_programs_router(
    programs: ProgramService | None, onboarding, sessions, *, enabled: bool
) -> APIRouter:
    router = APIRouter(tags=["Programs"])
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

    def service(_state: Annotated[OnboardingState, Depends(gate)]) -> ProgramService:
        # The off switch is checked after sign-in, so it tells strangers nothing.
        if not enabled:
            raise ProgramsDisabledError("Programs is not enabled")
        if programs is None:
            raise ProgramUnavailableError("Programs dependencies are unavailable")
        return programs

    State = Annotated[OnboardingState, Depends(gate)]
    Service = Annotated[ProgramService, Depends(service)]
    TimezoneQuery = Annotated[ProgramsTimezoneQuery, Query()]
    errors = documented_errors(401, 403, 404, 409, 422, 500, 503)

    @router.get(
        PREFIX,
        operation_id="get_programs_overview",
        response_model=ProgramsOverviewResponse,
        responses=errors,
        summary="Read the current program and past programs",
        description=(
            "Programs contract 1.0. The timezone decides what today is. An account has at "
            "most one open program. A finished program stays current for 7 days. "
            "Yesterday and today are the only days that can be logged."
        ),
    )
    def overview(
        request: Request, query: TimezoneQuery, state: State, programs: Service
    ) -> ProgramsOverviewResponse:
        return ProgramsOverviewResponse.build(
            programs.overview(
                state.user_account_id, query.timezone, get_request_id(request)
            )
        )

    @router.post(
        PREFIX,
        status_code=201,
        operation_id="create_program",
        response_model=ProgramResponse,
        responses=errors,
    )
    def create(
        payload: CreateProgramRequest,
        request: Request,
        state: State,
        programs: Service,
        key: Annotated[
            str,
            Header(
                alias="Idempotency-Key",
                min_length=1,
                max_length=128,
                pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
            ),
        ],
    ) -> ProgramResponse:
        return ProgramResponse.build(
            programs.create(
                state.user_account_id,
                payload.intent(),
                payload.timezone,
                key,
                get_request_id(request),
            )
        )

    @router.get(
        PREFIX + "/{program_id}",
        operation_id="get_program",
        response_model=ProgramResponse,
        responses=errors,
    )
    def get(
        program_id: UUID,
        request: Request,
        query: TimezoneQuery,
        state: State,
        programs: Service,
    ) -> ProgramResponse:
        return ProgramResponse.build(
            programs.get(
                state.user_account_id,
                program_id,
                query.timezone,
                get_request_id(request),
            )
        )

    @router.put(
        PREFIX + "/{program_id}",
        operation_id="edit_program",
        response_model=ProgramResponse,
        responses=errors,
        summary="Replace the name, check-in time and habits",
        description=(
            "Habits left out are removed. Days before today keep the habits and points "
            "they were logged with. The start date and length do not change."
        ),
    )
    def edit(
        program_id: UUID,
        payload: EditProgramRequest,
        request: Request,
        state: State,
        programs: Service,
    ) -> ProgramResponse:
        return ProgramResponse.build(
            programs.edit(
                state.user_account_id,
                program_id,
                payload.expected_version,
                payload.edit(),
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.delete(
        PREFIX + "/{program_id}",
        status_code=204,
        operation_id="delete_program",
        responses=errors,
        response_class=Response,
        summary="Delete a program and all of its check-ins",
    )
    def delete(
        program_id: UUID, request: Request, state: State, programs: Service
    ) -> Response:
        programs.delete(state.user_account_id, program_id, get_request_id(request))
        return Response(status_code=204)

    def action(name: str, summary: str):
        @router.post(
            PREFIX + "/{program_id}/" + name,
            operation_id=f"{name}_program",
            response_model=ProgramResponse,
            responses=errors,
            summary=summary,
        )
        def run(
            program_id: UUID,
            payload: ProgramActionRequest,
            request: Request,
            state: State,
            programs: Service,
        ) -> ProgramResponse:
            return ProgramResponse.build(
                getattr(programs, name)(
                    state.user_account_id,
                    program_id,
                    payload.expected_version,
                    payload.timezone,
                    get_request_id(request),
                )
            )

    action("pause", "Pause from today. Paused days never count against a week")
    action("resume", "Resume from today")
    action("end", "End today and keep the history")

    @router.patch(
        PREFIX + "/{program_id}/days/{local_date}",
        operation_id="log_program_day",
        response_model=ProgramResponse,
        responses=errors,
        summary="Log today or yesterday",
        description=(
            "Only the fields given change, so repeating a request is safe. A day with "
            "nothing left on it goes back to not logged."
        ),
    )
    def log_day(
        program_id: UUID,
        local_date: date,
        payload: LogDayRequest,
        request: Request,
        state: State,
        programs: Service,
    ) -> ProgramResponse:
        return ProgramResponse.build(
            programs.log_day(
                state.user_account_id,
                program_id,
                local_date,
                payload.log(),
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.get(
        PREFIX + "/{program_id}/weeks/{week_number}",
        operation_id="get_program_week",
        response_model=WeekResponse,
        responses=errors,
    )
    def week(
        program_id: UUID,
        week_number: Annotated[int, Path(ge=1, le=26)],
        request: Request,
        query: TimezoneQuery,
        state: State,
        programs: Service,
    ) -> WeekResponse:
        return WeekResponse.build(
            programs.week(
                state.user_account_id,
                program_id,
                week_number,
                query.timezone,
                get_request_id(request),
            )
        )

    return router
