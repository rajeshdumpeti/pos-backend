"""Explicit composition of Google sign-in."""

from sqlalchemy import Engine

from app.application.authentication_security import (
    AuthenticationAdmission,
    LimiterUnavailableError,
)
from app.application.google_sign_in import (
    GoogleIdentityVerifier,
    GoogleSignInService,
    SessionOpener,
)
from app.config import Settings
from app.domain.google_sign_in import GoogleUnavailableError
from app.infrastructure.authentication.composition import registration_policy
from app.infrastructure.authentication.google_identity import GoogleIdTokenVerifier
from app.infrastructure.authentication.registration import (
    Argon2idPasswordHasher,
    EmailValidatorNormalizer,
    SafeAuthenticationEventLogger,
)
from app.infrastructure.authentication.unit_of_work import (
    SqlAlchemyAuthenticationUnitOfWork,
)
from app.infrastructure.database import create_session_factory


class SignInTryLimiter:
    """Counts together with the tries on the sign-in page, per email."""

    def __init__(self, admission: AuthenticationAdmission) -> None:
        self._admission = admission

    def seconds_to_wait(self, email: str) -> int:
        try:
            return self._admission.check_identity("sign_in", email, email=True)
        except LimiterUnavailableError:
            raise GoogleUnavailableError("Password tries can't be counted") from None


def compose_google_verifier(settings: Settings) -> GoogleIdentityVerifier | None:
    if not settings.google_sign_in_enabled:
        return None
    return GoogleIdTokenVerifier(settings.google_client_ids)


def compose_google_sign_in(
    engine: Engine,
    settings: Settings,
    verifier: GoogleIdentityVerifier | None,
    sessions: SessionOpener | None,
    admission: AuthenticationAdmission,
) -> GoogleSignInService | None:
    if verifier is None or sessions is None:
        return None
    factory = create_session_factory(engine)
    return GoogleSignInService(
        lambda request_id: SqlAlchemyAuthenticationUnitOfWork(
            factory, request_id=request_id
        ),
        verifier,
        sessions,
        Argon2idPasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost_kib=settings.argon2_memory_cost_kib,
            parallelism=settings.argon2_parallelism,
        ),
        SignInTryLimiter(admission),
        EmailValidatorNormalizer(),
        SafeAuthenticationEventLogger(),
        registration_policy(settings),
    )
