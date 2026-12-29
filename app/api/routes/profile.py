"""Profile routes. Thin: authentication, the off switch and the contract."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import documented_errors
from app.api.profile_schemas import (
    AccountDeletionSummaryResponse,
    ChangeAccountPasswordRequest,
    ChangeProfileRequest,
    DeleteAccountRequest,
    PasswordRefusedResponse,
    ProfileResponse,
)
from app.application.profile import Person, ProfileService
from app.application.session_lifecycle import (
    AuthenticationRequiredError,
    EmailSessionService,
)
from app.core import get_request_id
from app.domain.profile import ProfileDisabledError, ProfileUnavailableError

PREFIX = "/api/v1/account"


def _password_errors(*codes: int) -> dict[int, dict[str, Any]]:
    responses = documented_errors(*codes, 401, 403, 404, 422, 429, 500, 503)
    responses[403]["description"] = "The password is not correct. The session is fine."
    responses[403]["model"] = PasswordRefusedResponse
    responses[429]["description"] = "Five wrong passwords. Wait fifteen minutes."
    responses[429]["headers"] = {
        **responses[429]["headers"],
        "Retry-After": {
            "description": "Seconds until the next try.",
            "schema": {"type": "integer", "minimum": 1, "maximum": 900},
        },
    }
    return responses


def create_profile_router(
    profile: ProfileService | None,
    sessions: EmailSessionService | None,
    *,
    enabled: bool,
) -> APIRouter:
    router = APIRouter(tags=["Profile"])
    bearer = HTTPBearer(auto_error=False)

    def person(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Security(bearer),
    ) -> Person:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise AuthenticationRequiredError("Authentication is required")
        if sessions is None:
            raise ProfileUnavailableError("Profile dependencies are unavailable")
        claims, _account = sessions.authenticate(
            credentials.credentials, get_request_id(request)
        )
        return Person(claims.account_id, claims.session_id)

    Asking = Annotated[Person, Depends(person)]

    def service(_person: Asking) -> ProfileService:
        # The off switch is checked after sign-in, so it tells strangers nothing.
        if not enabled:
            raise ProfileDisabledError("Profile is not enabled")
        if profile is None:
            raise ProfileUnavailableError("Profile dependencies are unavailable")
        return profile

    Service = Annotated[ProfileService, Depends(service)]
    errors = documented_errors(401, 404, 422, 500, 503)

    @router.get(
        PREFIX + "/profile",
        operation_id="get_profile",
        response_model=ProfileResponse,
        responses=errors,
        summary="Read name, email and how weights are shown",
        description="Profile contract 1.0. Works before sign-up is finished, too.",
    )
    def get_profile(
        request: Request, asking: Asking, profiles: Service
    ) -> ProfileResponse:
        return ProfileResponse.build(profiles.read(asking, get_request_id(request)))

    @router.patch(
        PREFIX + "/profile",
        operation_id="change_profile",
        response_model=ProfileResponse,
        responses=errors,
        summary="Change the name or how weights are shown",
        description=(
            "Only the fields that are sent change. The weight unit changes how weights "
            "are shown, in the workout plan too. Stored weights are grams and stay."
        ),
    )
    def change_profile(
        payload: ChangeProfileRequest,
        request: Request,
        asking: Asking,
        profiles: Service,
    ) -> ProfileResponse:
        return ProfileResponse.build(
            profiles.change(
                asking,
                get_request_id(request),
                display_name=payload.display_name,
                weight_unit=payload.weight_unit,
            )
        )

    @router.get(
        PREFIX + "/deletion-summary",
        operation_id="get_account_deletion_summary",
        response_model=AccountDeletionSummaryResponse,
        responses=errors,
        summary="Count what deleting the account would remove",
    )
    def get_summary(
        request: Request, asking: Asking, profiles: Service
    ) -> AccountDeletionSummaryResponse:
        return AccountDeletionSummaryResponse.build(
            profiles.deletion_summary(asking, get_request_id(request))
        )

    @router.post(
        PREFIX + "/password",
        operation_id="change_account_password",
        status_code=status.HTTP_204_NO_CONTENT,
        responses=_password_errors(400),
        summary="Change the password while signed in",
        description=(
            "This session stays. Every other session ends. The current password is "
            "checked first; wrong tries count together with those of deleting."
        ),
    )
    def change_password(
        payload: ChangeAccountPasswordRequest,
        request: Request,
        asking: Asking,
        profiles: Service,
    ) -> Response:
        profiles.change_password(
            asking,
            payload.current_password.get_secret_value(),
            payload.new_password.get_secret_value(),
            get_request_id(request),
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.post(
        PREFIX + "/deletion",
        operation_id="delete_account",
        status_code=status.HTTP_204_NO_CONTENT,
        responses=_password_errors(400),
        summary="Delete the account and everything in it",
        description=(
            "Final, at once and in one step: account, sessions and every record go. "
            "There is no way back. One short email confirms it, and then the address "
            "is removed as well. Confirmed with the password, or with a fresh ID token of "
            "the connected Google account (400 google_credential_invalid, 403 "
            "google_account_mismatch)."
        ),
    )
    def delete_account(
        payload: DeleteAccountRequest,
        request: Request,
        asking: Asking,
        profiles: Service,
    ) -> Response:
        if payload.google_id_token is not None:
            profiles.delete_account_with_google(
                asking,
                payload.google_id_token.get_secret_value(),
                get_request_id(request),
            )
        else:
            assert payload.password is not None  # the schema wants exactly one
            profiles.delete_account(
                asking, payload.password.get_secret_value(), get_request_id(request)
            )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return router
