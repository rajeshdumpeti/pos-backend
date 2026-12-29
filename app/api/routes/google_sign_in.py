"""The Google sign-in route. Thin: the off switch and the contract."""

from dataclasses import asdict

from fastapi import APIRouter, Request, Response

from app.api.authentication_schemas import SessionTokenResponse
from app.api.google_sign_in_schemas import GoogleSignInRequest
from app.api.routes.authentication import _responses
from app.application.email_registration import LegalAcceptance
from app.application.google_sign_in import GoogleSignInCommand, GoogleSignInService
from app.core import get_request_id
from app.domain.google_sign_in import (
    GoogleSignInDisabledError,
    GoogleUnavailableError,
)

_LEGAL = {"terms_accepted", "privacy_accepted", "terms_version", "privacy_version"}


def _google_responses() -> dict:
    responses = _responses(400, 403, 409, 413, 415, 422, 429, 500, 503)
    responses[400]["description"] = (
        "google_credential_invalid: ask Google again. Legal consent errors are those of "
        "registration."
    )
    responses[403]["description"] = (
        "google_password_incorrect or account_unavailable."
    )
    responses[409]["description"] = (
        "google_sign_up_required: ask, then send create_account. google_password_required: "
        "ask for the POS password, then send it. legal_acceptance_outdated: refetch the policy."
    )
    responses[404] = {
        **responses[409],
        "description": "google_sign_in_not_enabled on this server.",
    }
    return responses


def create_google_sign_in_router(
    service: GoogleSignInService | None, *, enabled: bool
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])

    @router.post(
        "/google/sessions",
        operation_id="create_google_session",
        summary="Sign in, sign up or connect with Google",
        description=(
            "Send the ID token first and alone. A known Google account is signed in. "
            "Otherwise the answer says what is missing, and the same ID token is sent again "
            "with it. ID tokens older than ten minutes are refused. Google passwords and "
            "Google access tokens are never sent to POS."
        ),
        response_model=SessionTokenResponse,
        responses=_google_responses(),
    )
    def sign_in(
        payload: GoogleSignInRequest, request: Request, response: Response
    ) -> SessionTokenResponse:
        if not enabled:
            raise GoogleSignInDisabledError("Google sign-in is not enabled")
        if service is None:
            raise GoogleUnavailableError("Google dependencies are unavailable")
        result = service.sign_in(
            GoogleSignInCommand(
                id_token=payload.id_token.get_secret_value(),
                request_id=get_request_id(request),
                password=(
                    None
                    if payload.password is None
                    else payload.password.get_secret_value()
                ),
                create_account=payload.create_account,
                legal=LegalAcceptance(
                    terms_accepted=payload.terms_accepted,
                    privacy_accepted=payload.privacy_accepted,
                    terms_version=payload.terms_version,
                    privacy_version=payload.privacy_version,
                    fields_supplied=frozenset(payload.model_fields_set & _LEGAL),
                ),
            )
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        return SessionTokenResponse(**asdict(result))

    return router
