"""Google sign-in against real PostgreSQL, guarded to the local pos_test database."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.application.account_eligibility import AccountUnavailableError
from app.application.email_registration import (
    LegalAcceptance,
    LegalAcceptanceOutdatedError,
    LegalConsentNotApplicableError,
    LegalConsentRequiredError,
    RegistrationPolicy,
)
from app.application.google_sign_in import GoogleSignInCommand, GoogleSignInService
from app.application.password_recovery import RequestPasswordResetCommand
from app.application.profile import Person, ProfileService
from app.application.session_lifecycle import InvalidCredentialsError, SignInCommand
from app.domain.authentication import AccountStatus
from app.domain.google_sign_in import (
    GoogleAccountMismatchError,
    GoogleCredentialInvalidError,
    GooglePasswordIncorrectError,
    GooglePasswordRequiredError,
    GooglePasswordTriesExceededError,
    GoogleSignInDisabledError,
    GoogleSignUpRequiredError,
)
from app.infrastructure.authentication.models import (
    AuthenticationEmailOutboxModel,
    EmailIdentityModel,
    ExternalProviderIdentityModel,
    RefreshSessionModel,
    SecurityEventModel,
    UserAccountModel,
)
from app.infrastructure.authentication.registration import (
    EmailValidatorNormalizer,
    LocalCompromisedPasswordChecker,
    SafeAuthenticationEventLogger,
)
from app.infrastructure.authentication.unit_of_work import (
    SqlAlchemyAuthenticationUnitOfWork,
)
from app.infrastructure.profile import SqlAlchemyProfileUnitOfWork
from tests.google_support import FakeGoogle
from tests.test_authentication_hardening_postgresql import session_service
from tests.test_password_recovery_postgresql import (  # noqa: F401
    NOW,
    FastHasher,
    _create_account,
    empty_tables,
    engine,
    pytestmark,
    recovery,
)

RID, EMAIL, PASSWORD = "google-postgres", "person@example.com", "the old long password"
LEGAL = LegalAcceptance(True, True, "terms-1", "privacy-1", frozenset({"terms_accepted"}))
POLICY = RegistrationPolicy(terms_version="terms-1", privacy_version="privacy-1")


class Tries:
    def __init__(self):
        self.wait, self.asked = 0, []

    def seconds_to_wait(self, email):
        self.asked.append(email)
        return self.wait


class Home:
    def __init__(self, engine, recovery):  # noqa: F811
        self.engine, self.google, self.tries = engine, FakeGoogle(), Tries()
        self.reset, self.cipher, self.factory = recovery
        self.sessions = session_service(self.factory)
        self.service = self.build(POLICY)

    def build(self, policy):
        return GoogleSignInService(
            lambda request_id: SqlAlchemyAuthenticationUnitOfWork(
                self.factory, request_id=request_id
            ),
            self.google.verifier,
            self.sessions,
            FastHasher(),
            self.tries,
            EmailValidatorNormalizer(),
            SafeAuthenticationEventLogger(),
            policy,
            clock=lambda: NOW,
        )

    def tap(self, service=None, *, claims=None, **command):
        return (service or self.service).sign_in(
            GoogleSignInCommand(self.google.proof(**(claims or {})), RID, **command)
        )

    def join(self, **options):
        return self.tap(create_account=True, legal=LEGAL, **options)

    def with_password(self):
        account = _create_account(self.factory)
        with SqlAlchemyAuthenticationUnitOfWork(self.factory, request_id=RID) as unit:
            unit.accounts.update_password_hash(
                account, FastHasher().hash(PASSWORD), NOW
            )
            unit.commit()
        return account

    def set(self, account, **values):
        with self.engine.begin() as connection:
            connection.execute(
                update(UserAccountModel)
                .where(UserAccountModel.id == account)
                .values(**values)
            )

    def profile(self, google=True):
        return ProfileService(
            lambda request_id: SqlAlchemyProfileUnitOfWork(
                self.factory, request_id=request_id
            ),
            FastHasher(),
            LocalCompromisedPasswordChecker(),
            self.cipher,
            SafeAuthenticationEventLogger(),
            google=self.google.verifier if google else None,
            clock=lambda: NOW,
        )

    def count(self, model):
        with Session(self.engine) as session:
            return session.scalar(select(func.count()).select_from(model))

    def events(self):
        with Session(self.engine) as session:
            return sorted(
                (event.event_type, event.provider)
                for event in session.scalars(select(SecurityEventModel))
            )


@pytest.fixture
def home(engine, recovery):  # noqa: F811
    return Home(engine, recovery)


def test_a_new_person_is_asked_first_and_then_has_an_account(home):
    with pytest.raises(GoogleSignUpRequiredError):
        home.tap()
    assert home.count(UserAccountModel) == 0
    first = home.join()
    assert first.onboarding_required is True
    with Session(home.engine) as session:
        account = session.get(UserAccountModel, first.account_id)
        assert (account.status, account.password_hash) == ("active", None)
        assert (account.display_name, account.terms_version) == (
            "Google Person",
            "terms-1",
        )
        assert account.privacy_accepted_at == account.email_verified_at == NOW
        email = session.scalar(select(EmailIdentityModel))
        assert (email.normalized_email, email.is_verified) == (EMAIL, True)
    # The session is an ordinary one, and the next tap is all it takes.
    assert home.sessions.current(first.access_token, RID).display_name
    again = home.tap()
    assert again.account_id == first.account_id
    assert again.session_id != first.session_id
    assert home.count(UserAccountModel) == 1
    assert home.events() == [
        ("google_account_created", "google"),
        ("google_sign_in_succeeded", "google"),
    ]


def test_legal_acceptance_is_the_same_as_for_email(home):
    for legal, error in (
        (LegalAcceptance(), LegalConsentRequiredError),
        (replace(LEGAL, privacy_accepted=False), LegalConsentRequiredError),
        (replace(LEGAL, terms_version="terms-0"), LegalAcceptanceOutdatedError),
    ):
        with pytest.raises(error):
            home.tap(create_account=True, legal=legal)
    local = home.build(RegistrationPolicy(legal_consent_required=False))
    with pytest.raises(LegalConsentNotApplicableError):
        home.tap(local, create_account=True, legal=LEGAL)
    assert home.count(UserAccountModel) == 0
    assert home.tap(local, create_account=True).account_id


def test_names_are_never_empty_or_too_long(home):
    home.join(claims={"name": "  "})
    home.join(claims={"sub": "2", "email": "b@example.com", "name": "x" * 300})
    with Session(home.engine) as session:
        names = {row.display_name for row in session.scalars(select(UserAccountModel))}
    assert names == {"person", "x" * 160}


def test_the_password_connects_an_existing_account_once(home):
    account = home.with_password()
    for command in ({}, {"create_account": True, "legal": LEGAL}):
        with pytest.raises(GooglePasswordRequiredError):
            home.tap(**command)
    assert home.tries.asked == []
    with pytest.raises(GooglePasswordIncorrectError):
        home.tap(password="not the password")
    assert home.count(ExternalProviderIdentityModel) == 0
    assert home.count(RefreshSessionModel) == 0
    assert home.tap(password=PASSWORD).account_id == account
    assert home.tries.asked == [EMAIL, EMAIL]
    assert home.tap().account_id == account
    # The password still works too.
    assert home.sessions.sign_in(SignInCommand(EMAIL, PASSWORD, RID)).account_id == account


def test_guessing_the_password_runs_out_of_tries(home):
    home.with_password()
    home.tries.wait = 300
    with pytest.raises(GooglePasswordTriesExceededError) as error:
        home.tap(password=PASSWORD)
    assert error.value.retry_after_seconds == 300
    assert home.count(ExternalProviderIdentityModel) == 0


def test_an_unconfirmed_registration_can_not_lie_in_wait(home):
    """Somebody registers a stranger's email and waits for the stranger to use Google."""
    trap = home.with_password()
    home.set(
        trap,
        status=AccountStatus.PENDING_VERIFICATION.value,
        email_verified_at=None,
    )
    with home.engine.begin() as connection:
        connection.execute(
            update(EmailIdentityModel).values(is_verified=False, verified_at=None)
        )
    with pytest.raises(GoogleSignUpRequiredError):
        home.tap()
    with pytest.raises(GoogleSignUpRequiredError):
        home.tap(password=PASSWORD)
    owner = home.join().account_id
    assert owner != trap
    assert home.count(UserAccountModel) == 1
    with pytest.raises(InvalidCredentialsError):
        home.sessions.sign_in(SignInCommand(EMAIL, PASSWORD, RID))


def test_a_second_google_account_with_the_same_email_stays_out(home):
    home.join()
    for command in ({}, {"password": "x"}, {"create_account": True, "legal": LEGAL}):
        with pytest.raises(AccountUnavailableError):
            home.tap(claims={"sub": "somebody-else"}, **command)


def test_the_google_account_counts_and_not_its_email(home):
    mine = home.join().account_id
    assert home.tap(claims={"email": "new-address@example.com"}).account_id == mine
    with Session(home.engine) as session:
        assert session.scalar(select(EmailIdentityModel.normalized_email)) == EMAIL


@pytest.mark.parametrize("status", ["disabled", "deactivated", "deletion_pending"])
def test_closed_accounts_stay_closed(home, status):
    account = home.join().account_id
    home.set(account, status=status)
    with pytest.raises(AccountUnavailableError):
        home.tap()


def test_two_taps_at_once_make_one_account(home):
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: home.join(), range(6)))
    assert len({result.account_id for result in results}) == 1
    assert home.count(UserAccountModel) == home.count(ExternalProviderIdentityModel) == 1


def test_no_reset_link_for_somebody_without_a_password(home):
    home.join()
    home.reset.request(RequestPasswordResetCommand(EMAIL, RID))
    assert home.count(AuthenticationEmailOutboxModel) == 0


def test_the_profile_knows_how_people_sign_in(home):
    joined = home.join()
    seen = home.profile().read(Person(joined.account_id, joined.session_id), RID)
    assert (seen.has_password, seen.google_connected) == (False, True)


def test_google_confirms_the_deletion(home):
    joined = home.join()
    person = Person(joined.account_id, joined.session_id)
    other = home.join(claims={"sub": "2", "email": "other@example.com"})
    with pytest.raises(GoogleSignInDisabledError):
        home.profile(google=False).delete_account_with_google(person, "x", RID)
    with pytest.raises(GoogleCredentialInvalidError):
        home.profile().delete_account_with_google(person, "x", RID)
    for claims in ({"sub": "2"}, {"sub": "unknown"}):
        with pytest.raises(GoogleAccountMismatchError):
            home.profile().delete_account_with_google(
                person, home.google.proof(**claims), RID
            )
    assert home.count(UserAccountModel) == 2
    home.profile().delete_account_with_google(person, home.google.proof(), RID)
    with Session(home.engine) as session:
        assert session.scalars(select(UserAccountModel.id)).all() == [other.account_id]
        assert session.scalar(
            select(AuthenticationEmailOutboxModel.recipient_normalized_email)
        ) == EMAIL
    # Everything is gone, so the same Google account is a new person again.
    with pytest.raises(GoogleSignUpRequiredError):
        home.tap()
