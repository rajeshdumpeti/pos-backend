"""Sign in, sign up and connect with Google.

One use case with three outcomes, decided only by what is stored:

1. The Google account is known: sign in.
2. Nobody has the email: create an account, after an explicit yes and the legal acceptance.
3. The email has a POS account with a password: that password connects the two, once.

An unconfirmed email registration never counts as an account. Whoever registered it did not prove
that the address is theirs, and Google just did, so it is replaced together with its password.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from app.application.account_eligibility import AccountUnavailableError
from app.application.authentication_persistence import (
    AuthenticationPersistenceUnavailableError,
    AuthenticationUnitOfWork,
    DuplicateNormalizedIdentityError,
    DuplicateProviderIdentityError,
)
from app.application.email_registration import (
    AuthenticationEventLogger,
    EmailNormalizer,
    LegalAcceptance,
    PasswordHasher,
    RegistrationPolicy,
    require_legal_acceptance,
)
from app.application.session_lifecycle import SessionTokenResult
from app.domain.authentication import (
    AccountId,
    AccountStatus,
    AuthenticationProvider,
    EmailIdentityRecord,
    ExternalProviderIdentityRecord,
    IdentityId,
    UserAccountRecord,
)
from app.domain.google_sign_in import (
    GoogleCredentialInvalidError,
    GoogleIdentity,
    GooglePasswordIncorrectError,
    GooglePasswordRequiredError,
    GooglePasswordTriesExceededError,
    GoogleSignInError,
    GoogleSignUpRequiredError,
    GoogleUnavailableError,
)
from app.domain.registration import NormalizedEmail

MAX_NAME_CHARACTERS = 160
GOOGLE = AuthenticationProvider.GOOGLE


class GoogleIdentityVerifier(Protocol):
    def verify(self, id_token: str) -> GoogleIdentity:
        """Return a verified identity, or raise a GoogleSignInError."""


class PasswordTryLimiter(Protocol):
    def seconds_to_wait(self, email: str) -> int:
        """Count one password try for this email. Zero means go on."""


class SessionOpener(Protocol):
    def open_session(
        self,
        unit: AuthenticationUnitOfWork,
        account: UserAccountRecord,
        event_type: str,
        request_id: str,
        now: datetime,
        provider: AuthenticationProvider | None = None,
    ) -> SessionTokenResult: ...


@dataclass(frozen=True, slots=True)
class GoogleSignInCommand:
    id_token: str = field(repr=False)
    request_id: str
    password: str | None = field(default=None, repr=False)
    create_account: bool = False
    legal: LegalAcceptance = field(default_factory=LegalAcceptance, repr=False)


class GoogleSignInService:
    def __init__(
        self,
        unit_of_work_factory: Callable[[str], AuthenticationUnitOfWork],
        verifier: GoogleIdentityVerifier,
        sessions: SessionOpener,
        password_hasher: PasswordHasher,
        password_tries: PasswordTryLimiter,
        email_normalizer: EmailNormalizer,
        event_logger: AuthenticationEventLogger,
        policy: RegistrationPolicy,
        *,
        clock: Callable[[], datetime] | None = None,
        identifier_factory: Callable[[], UUID] = uuid4,
    ) -> None:
        self._units = unit_of_work_factory
        self._verifier = verifier
        self._sessions = sessions
        self._hasher = password_hasher
        self._tries = password_tries
        self._emails = email_normalizer
        self._events = event_logger
        self._policy = policy
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ids = identifier_factory

    def sign_in(self, command: GoogleSignInCommand) -> SessionTokenResult:
        # Asking Google may take a moment, so it happens before any row is locked.
        try:
            google = self._verifier.verify(command.id_token)
            email = self._email(google)
            result = self._with_retry(command, google, email)
        except GoogleSignInError as error:
            self._log(command.request_id, "rejected", _CATEGORIES.get(type(error)))
            raise
        except AuthenticationPersistenceUnavailableError as error:
            self._log(command.request_id, "unavailable", "dependency_unavailable")
            raise GoogleUnavailableError("Google sign-in is unavailable") from error
        self._log(command.request_id, "succeeded", None, result)
        return result

    def _with_retry(
        self,
        command: GoogleSignInCommand,
        google: GoogleIdentity,
        email: NormalizedEmail,
    ) -> SessionTokenResult:
        for last in (False, True):
            try:
                return self._once(command, google, email)
            except (DuplicateNormalizedIdentityError, DuplicateProviderIdentityError):
                # The same person tapped twice, or registered elsewhere a moment ago. The second
                # look finds what the other request has just stored.
                if last:
                    raise GoogleUnavailableError(
                        "Google sign-in changed concurrently"
                    ) from None
        raise AssertionError("google sign-in retry loop exhausted")

    def _once(
        self,
        command: GoogleSignInCommand,
        google: GoogleIdentity,
        email: NormalizedEmail,
    ) -> SessionTokenResult:
        now = self._clock()
        with self._units(command.request_id) as unit:
            known = unit.provider_identities.get_by_subject(GOOGLE, google.subject)
            if known is not None:
                account = self._usable(
                    unit.accounts.get_for_update(known.user_account_id)
                )
                unit.provider_identities.mark_used(known.id, email.comparison, now)
                event = "google_sign_in_succeeded"
            else:
                account, event = self._first_time(unit, command, google, email, now)
            result = self._sessions.open_session(
                unit, account, event, command.request_id, now, GOOGLE
            )
            unit.commit()
        return result

    def _first_time(
        self,
        unit: AuthenticationUnitOfWork,
        command: GoogleSignInCommand,
        google: GoogleIdentity,
        email: NormalizedEmail,
        now: datetime,
    ) -> tuple[UserAccountRecord, str]:
        identity = unit.email_identities.get_by_normalized_email_for_update(
            email.comparison
        )
        account = (
            None
            if identity is None
            else unit.accounts.get_for_update(identity.user_account_id)
        )
        if account is None or account.status is AccountStatus.PENDING_VERIFICATION:
            if not command.create_account:
                raise GoogleSignUpRequiredError("A new account needs confirmation")
            account = self._create(unit, command, google, email, account, now)
            event = "google_account_created"
        else:
            self._usable(account)
            # The account row is locked now. Another tap of the same person may have connected
            # Google between the first look and this lock.
            if unit.provider_identities.get_by_subject(GOOGLE, google.subject):
                return account, "google_sign_in_succeeded"
            self._require_password(account, email, command.password)
            event = "google_account_connected"
        unit.provider_identities.add(
            ExternalProviderIdentityRecord(
                id=IdentityId(self._ids()),
                user_account_id=account.id,
                provider=GOOGLE,
                provider_subject=google.subject,
                email_snapshot=email.comparison,
                email_verified=True,
                first_authenticated_at=now,
                last_authenticated_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        return account, event

    def _create(
        self,
        unit: AuthenticationUnitOfWork,
        command: GoogleSignInCommand,
        google: GoogleIdentity,
        email: NormalizedEmail,
        unconfirmed: UserAccountRecord | None,
        now: datetime,
    ) -> UserAccountRecord:
        require_legal_acceptance(self._policy, command.legal)
        if unconfirmed is not None:
            unit.accounts.delete_unconfirmed(unconfirmed.id)
        required = self._policy.legal_consent_required
        name = (google.name or "").strip() or email.display.partition("@")[0]
        account = UserAccountRecord(
            id=AccountId(self._ids()),
            status=AccountStatus.ACTIVE,
            display_name=name[:MAX_NAME_CHARACTERS],
            password_hash=None,
            email_verified_at=now,
            onboarding_required=True,
            authentication_epoch=0,
            terms_version=command.legal.terms_version if required else None,
            terms_accepted_at=now if required else None,
            privacy_version=command.legal.privacy_version if required else None,
            privacy_accepted_at=now if required else None,
            created_at=now,
            updated_at=now,
        )
        unit.accounts.add(account)
        unit.email_identities.add(
            EmailIdentityRecord(
                id=IdentityId(self._ids()),
                user_account_id=account.id,
                display_email=email.display,
                normalized_email=email.comparison,
                is_verified=True,
                is_primary=True,
                created_at=now,
                updated_at=now,
                verified_at=now,
            )
        )
        return account

    def _require_password(
        self, account: UserAccountRecord, email: NormalizedEmail, password: str | None
    ) -> None:
        if account.password_hash is None:
            # Another Google account already owns this email here. A proof for a second one is
            # not enough to get in, because addresses can be given to somebody else.
            raise AccountUnavailableError("Account is unavailable")
        if password is None:
            raise GooglePasswordRequiredError("The account password is required")
        # The same tries as on the sign-in page. Otherwise this would be a second door for guessing.
        wait = self._tries.seconds_to_wait(email.comparison)
        if wait:
            raise GooglePasswordTriesExceededError(wait)
        if not self._hasher.verify(account.password_hash, password):
            raise GooglePasswordIncorrectError("Password is incorrect")

    def _email(self, google: GoogleIdentity) -> NormalizedEmail:
        try:
            return self._emails.normalize(google.email)
        except ValueError:
            raise GoogleCredentialInvalidError("Google proof is invalid") from None

    @staticmethod
    def _usable(account: UserAccountRecord | None) -> UserAccountRecord:
        if (
            account is None
            or account.status is not AccountStatus.ACTIVE
            or account.email_verified_at is None
        ):
            raise AccountUnavailableError("Account is unavailable")
        return account

    def _log(
        self,
        request_id: str,
        outcome: str,
        category: str | None,
        result: SessionTokenResult | None = None,
    ) -> None:
        self._events.emit(
            event="authentication_operation",
            operation="google_sign_in",
            outcome=outcome,
            request_id=request_id,
            error_category=category,
            account_id=None if result is None else result.account_id,
            session_id=None if result is None else result.session_id,
        )


_CATEGORIES: dict[type[GoogleSignInError], str] = {
    GoogleCredentialInvalidError: "invalid_credentials",
    GooglePasswordIncorrectError: "invalid_credentials",
    GooglePasswordTriesExceededError: "rate_limited",
    GoogleUnavailableError: "dependency_unavailable",
    GoogleSignUpRequiredError: "google_sign_up_required",
    GooglePasswordRequiredError: "google_password_required",
}
