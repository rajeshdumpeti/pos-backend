"""Use cases behind the avatar: name, units, password and deleting the account."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import math
from typing import Protocol, Self
from uuid import UUID, uuid4

from app.application.authentication_persistence import (
    AuthenticationPersistenceUnavailableError,
    AuthenticationUnitOfWork,
)
from app.application.email_registration import (
    AuthenticationEventLogger,
    CompromisedPasswordChecker,
    EncryptedOutboxPayload,
    PasswordHasher,
)
from app.application.google_sign_in import GoogleIdentityVerifier
from app.application.session_lifecycle import AccessTokenInvalidError
from app.domain.authentication import (
    AccountId,
    AccountStatus,
    AuthenticationEmailOutboxRecord,
    AuthenticationProvider,
    OutboxMessageKind,
    OutboxStatus,
    RefreshSessionId,
    SecurityEventRecord,
    UserAccountRecord,
)
from app.domain.google_sign_in import (
    GoogleAccountMismatchError,
    GoogleSignInDisabledError,
)
from app.domain.profile import (
    MAX_PASSWORD_TRIES,
    PASSWORD_LOCK,
    DeletionSummary,
    NewPasswordRejectedError,
    PasswordIncorrectError,
    PasswordTriesExceededError,
    Profile,
    ProfileUnavailableError,
    ProfileValidationError,
    ShownWeight,
    clean_name,
)
from app.domain.registration import PasswordPolicyError, require_password_length


@dataclass(frozen=True, slots=True)
class PasswordTries:
    failed: int
    last_failed_at: datetime
    locked_until: datetime | None


class ProfileRepository(Protocol):
    def weight_unit(self, account_id: AccountId) -> ShownWeight | None: ...
    def set_weight_unit(
        self, account_id: AccountId, unit: ShownWeight, now: datetime
    ) -> None: ...
    def set_name(self, account_id: AccountId, name: str, now: datetime) -> None: ...
    def summary(self, account_id: AccountId) -> DeletionSummary: ...
    def tries(self, account_id: AccountId) -> PasswordTries | None: ...
    def save_tries(self, account_id: AccountId, tries: PasswordTries) -> None: ...
    def clear_tries(self, account_id: AccountId) -> None: ...
    def revoke_other_sessions(
        self, account_id: AccountId, keep: RefreshSessionId, now: datetime
    ) -> int: ...
    def delete_account(self, account_id: AccountId) -> None: ...


class ProfileUnitOfWork(AuthenticationUnitOfWork, Protocol):
    @property
    def profile(self) -> ProfileRepository: ...
    def __enter__(self) -> Self: ...


class AccountDeletedCipher(Protocol):
    def encrypt_account_deleted(self, *, context: bytes) -> EncryptedOutboxPayload: ...


@dataclass(frozen=True, slots=True)
class Person:
    """Who is asking, taken from a verified access token."""

    account_id: AccountId
    session_id: RefreshSessionId


class ProfileService:
    def __init__(
        self,
        unit_of_work_factory: Callable[[str], ProfileUnitOfWork],
        password_hasher: PasswordHasher,
        compromised_passwords: CompromisedPasswordChecker,
        outbox_cipher: AccountDeletedCipher,
        event_logger: AuthenticationEventLogger,
        *,
        google: GoogleIdentityVerifier | None = None,
        clock: Callable[[], datetime] | None = None,
        identifier_factory: Callable[[], UUID] = uuid4,
    ) -> None:
        self._units = unit_of_work_factory
        self._hasher = password_hasher
        self._compromised = compromised_passwords
        self._cipher = outbox_cipher
        self._events = event_logger
        self._google = google
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ids = identifier_factory

    def read(self, person: Person, request_id: str) -> Profile:
        try:
            with self._units(request_id) as unit:
                return self._profile(unit, self._account(unit, person))
        except AuthenticationPersistenceUnavailableError as error:
            raise ProfileUnavailableError("Profile is unavailable") from error

    def change(
        self,
        person: Person,
        request_id: str,
        *,
        display_name: str | None = None,
        weight_unit: ShownWeight | None = None,
    ) -> Profile:
        if display_name is None and weight_unit is None:
            raise ProfileValidationError("Nothing to change")
        name = None if display_name is None else clean_name(display_name)
        now = self._clock()
        try:
            with self._units(request_id) as unit:
                self._account(unit, person)
                if name is not None:
                    unit.profile.set_name(person.account_id, name, now)
                if weight_unit is not None:
                    unit.profile.set_weight_unit(person.account_id, weight_unit, now)
                result = self._profile(unit, self._account(unit, person))
                unit.commit()
        except AuthenticationPersistenceUnavailableError as error:
            raise ProfileUnavailableError("Profile is unavailable") from error
        return result

    def deletion_summary(self, person: Person, request_id: str) -> DeletionSummary:
        try:
            with self._units(request_id) as unit:
                self._account(unit, person)
                return unit.profile.summary(person.account_id)
        except AuthenticationPersistenceUnavailableError as error:
            raise ProfileUnavailableError("Profile is unavailable") from error

    def change_password(
        self, person: Person, current: str, new: str, request_id: str
    ) -> None:
        """This phone stays signed in. Every other session ends."""
        now = self._clock()
        try:
            with self._units(request_id) as unit:
                account = self._account(unit, person)
                refused = self._refused(unit, account, current, now)
                if refused is None:
                    self._require_new_password(current, new)
                    unit.accounts.update_password_hash(
                        account.id, self._hasher.hash(new), now
                    )
                    unit.password_reset_challenges.consume_active_for_account(
                        account.id, now
                    )
                    unit.profile.revoke_other_sessions(
                        account.id, person.session_id, now
                    )
                    unit.security_events.append(
                        self._event("password_changed", request_id, now, person)
                    )
                # A wrong try is saved too, otherwise nobody would ever run out of tries.
                unit.commit()
        except AuthenticationPersistenceUnavailableError as error:
            raise ProfileUnavailableError("Profile is unavailable") from error
        self._finish("password_change", request_id, refused)

    def delete_account(self, person: Person, password: str, request_id: str) -> None:
        """Removes the account and everything that belongs to it, in one transaction."""
        now = self._clock()
        try:
            with self._units(request_id) as unit:
                account = self._account(unit, person)
                refused = self._refused(unit, account, password, now)
                if refused is None:
                    self._remove(unit, account, request_id, now)
                unit.commit()
        except AuthenticationPersistenceUnavailableError as error:
            raise ProfileUnavailableError("Profile is unavailable") from error
        self._finish("account_deletion", request_id, refused)

    def delete_account_with_google(
        self, person: Person, id_token: str, request_id: str
    ) -> None:
        """The same, confirmed by the connected Google account instead of a password."""
        if self._google is None:
            raise GoogleSignInDisabledError("Google sign-in is not enabled")
        google = self._google.verify(id_token)
        now = self._clock()
        try:
            with self._units(request_id) as unit:
                account = self._account(unit, person)
                connected = unit.provider_identities.get_by_subject(
                    AuthenticationProvider.GOOGLE, google.subject
                )
                if connected is None or connected.user_account_id != account.id:
                    raise GoogleAccountMismatchError("Another Google account")
                self._remove(unit, account, request_id, now)
                unit.commit()
        except AuthenticationPersistenceUnavailableError as error:
            raise ProfileUnavailableError("Profile is unavailable") from error
        self._finish("account_deletion", request_id, None)

    def _remove(
        self,
        unit: ProfileUnitOfWork,
        account: UserAccountRecord,
        request_id: str,
        now: datetime,
    ) -> None:
        identity = unit.email_identities.get_primary_for_account_for_update(account.id)
        unit.profile.delete_account(account.id)
        # The record that it happened, without saying whose account it was.
        unit.security_events.append(self._event("account_deleted", request_id, now))
        if identity is not None:
            self._say_goodbye(unit, identity.normalized_email, now)

    def _say_goodbye(
        self, unit: ProfileUnitOfWork, recipient: str, now: datetime
    ) -> None:
        """One short email. The dispatcher removes the row, with its address, once sent."""
        message_id = self._ids()
        context = f"account-deleted:{message_id}"
        payload = self._cipher.encrypt_account_deleted(context=context.encode("ascii"))
        unit.email_outbox.add(
            AuthenticationEmailOutboxRecord(
                id=message_id,
                user_account_id=None,
                message_kind=OutboxMessageKind.ACCOUNT_DELETED,
                recipient_normalized_email=recipient,
                payload_ciphertext=payload.ciphertext,
                encryption_key_id=payload.key_id,
                encryption_key_version=payload.key_version,
                deduplication_key=context,
                status=OutboxStatus.PENDING,
                created_at=now,
                available_at=now,
            )
        )

    def _refused(
        self,
        unit: ProfileUnitOfWork,
        account: UserAccountRecord,
        password: str,
        now: datetime,
    ) -> PasswordIncorrectError | PasswordTriesExceededError | None:
        """Checks the password and counts wrong tries. The account row is locked."""
        tries = unit.profile.tries(account.id)
        if tries is not None and tries.locked_until is not None:
            if now < tries.locked_until:
                return self._locked(tries.locked_until, now)
            tries = None
        if account.password_hash is not None and self._hasher.verify(
            account.password_hash, password
        ):
            unit.profile.clear_tries(account.id)
            return None
        # Old tries are forgotten after the same fifteen minutes.
        recent = tries is not None and now - tries.last_failed_at < PASSWORD_LOCK
        failed = tries.failed + 1 if recent else 1
        locked_until = now + PASSWORD_LOCK if failed >= MAX_PASSWORD_TRIES else None
        unit.profile.save_tries(account.id, PasswordTries(failed, now, locked_until))
        if locked_until is not None:
            return self._locked(locked_until, now)
        return PasswordIncorrectError(MAX_PASSWORD_TRIES - failed)

    @staticmethod
    def _locked(until: datetime, now: datetime) -> PasswordTriesExceededError:
        return PasswordTriesExceededError(
            max(1, math.ceil((until - now).total_seconds()))
        )

    def _require_new_password(self, current: str, new: str) -> None:
        try:
            require_password_length(new)
        except PasswordPolicyError as error:
            raise NewPasswordRejectedError("Password was rejected") from error
        if new == current or self._compromised.is_compromised(new):
            raise NewPasswordRejectedError("Password was rejected")

    @staticmethod
    def _account(unit: ProfileUnitOfWork, person: Person) -> UserAccountRecord:
        account = unit.accounts.get_for_update(person.account_id)
        if account is None or account.status is not AccountStatus.ACTIVE:
            raise AccessTokenInvalidError("Access token is invalid")
        return account

    @staticmethod
    def _profile(unit: ProfileUnitOfWork, account: UserAccountRecord) -> Profile:
        identity = unit.email_identities.get_primary_for_account_for_update(account.id)
        return Profile(
            display_name=account.display_name,
            email="" if identity is None else identity.display_email,
            weight_unit=unit.profile.weight_unit(account.id),
            has_password=account.password_hash is not None,
            google_connected=unit.provider_identities.get_for_account(
                AuthenticationProvider.GOOGLE, account.id
            )
            is not None,
        )

    def _event(
        self,
        event_type: str,
        request_id: str,
        now: datetime,
        person: Person | None = None,
    ) -> SecurityEventRecord:
        return SecurityEventRecord(
            id=self._ids(),
            event_type=event_type,
            occurred_at=now,
            user_account_id=None if person is None else person.account_id,
            refresh_session_id=None if person is None else person.session_id,
            request_id=request_id,
        )

    def _finish(
        self,
        operation: str,
        request_id: str,
        refused: PasswordIncorrectError | PasswordTriesExceededError | None,
    ) -> None:
        self._events.emit(
            event="authentication_operation",
            operation=operation,
            outcome="succeeded" if refused is None else "rejected",
            request_id=request_id,
        )
        if refused is not None:
            raise refused
