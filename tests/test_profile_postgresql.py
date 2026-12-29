"""Profile against real PostgreSQL. Destructive, so guarded to the local pos_test database."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
import pytest
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.email_registration import AuthenticationCryptographyError
from app.application.password_recovery import RequestPasswordResetCommand
from app.application.profile import Person, ProfileService
from app.application.session_lifecycle import (
    AccessTokenInvalidError,
    InvalidCredentialsError,
    RefreshCommand,
    RefreshSessionInvalidError,
    SignInCommand,
)
from app.domain.focus import FocusIntent
from app.domain.onboarding import CONTRACT_VERSION, PRIORITY_LIFE_AREAS
from app.domain.profile import (
    NewPasswordRejectedError,
    PasswordIncorrectError,
    PasswordTriesExceededError,
    ProfileValidationError,
    ShownWeight,
)
from app.domain.review import Reason
from app.infrastructure.authentication.models import (
    AuthenticationAttemptStateModel,
    AuthenticationEmailOutboxModel,
    PasswordResetChallengeModel,
    RefreshSessionModel,
    SecurityEventModel,
    UserAccountModel,
)
from app.infrastructure.authentication.registration import (
    LocalCompromisedPasswordChecker,
    SafeAuthenticationEventLogger,
)
from app.infrastructure.authentication.unit_of_work import (
    SqlAlchemyAuthenticationUnitOfWork,
)
from app.infrastructure.onboarding_models import OnboardingStateModel
from app.infrastructure.profile import SqlAlchemyProfileUnitOfWork
from app.infrastructure.relational import RELATIONAL_METADATA
from app.infrastructure.workout_models import WorkoutPlanExerciseModel, WorkoutPlanModel
from tests import test_programs_postgresql as programs
from tests import test_workouts_postgresql as workouts
from tests.postgresql_support import bind_alembic_to_test_database
from tests.test_authentication_hardening_postgresql import session_service
from tests.test_password_recovery_postgresql import (  # noqa: F401
    NOW,
    TEST_URL,
    FastHasher,
    _create_account,
    empty_tables,
    engine,
    pytestmark,
    recovery,
)
from tests.test_review_postgresql import MONDAY, ZONE, World

RID, EMAIL = "profile-postgres", "person@example.com"
OLD, NEW = "the old long password", "a brand new long password"


class Home:
    """One real account, signed in on two phones."""

    def __init__(self, engine, recovery):  # noqa: F811
        self.engine, self.now = engine, NOW
        self.reset, self.cipher, self.factory = recovery
        self.account = _create_account(self.factory)
        with SqlAlchemyAuthenticationUnitOfWork(self.factory, request_id=RID) as unit:
            unit.accounts.update_password_hash(
                self.account, FastHasher().hash(OLD), NOW
            )
            unit.commit()
        self.sessions = session_service(self.factory)
        self.here, self.other = self.sign_in(), self.sign_in()
        self.person = Person(self.account, self.here.session_id)
        self.profile = self.service(self.cipher)

    def service(self, cipher):
        return ProfileService(
            lambda request_id: SqlAlchemyProfileUnitOfWork(
                self.factory, request_id=request_id
            ),
            FastHasher(),
            LocalCompromisedPasswordChecker(),
            cipher,
            SafeAuthenticationEventLogger(),
            clock=lambda: self.now,
        )

    def sign_in(self, password=OLD):
        return self.sessions.sign_in(SignInCommand(EMAIL, password, RID))

    def onboard(self, unit_system="metric"):
        with self.engine.begin() as connection:
            connection.execute(
                insert(OnboardingStateModel).values(
                    user_account_id=self.account,
                    contract_version=CONTRACT_VERSION,
                    version=4,
                    priority_life_areas=[PRIORITY_LIFE_AREAS[0]],
                    unit_system=unit_system,
                    unit_system_confirmed=True,
                    currency="USD",
                    currency_confirmed=True,
                    goals={"target_weight": {"value": "80", "unit": "kg"}},
                    integration_preferences={},
                    notification_preferences={},
                    completed_at=NOW,
                    created_at=NOW,
                    updated_at=NOW,
                )
            )

    def all(self, statement):
        with Session(self.engine) as opened:
            return opened.execute(statement).all()

    def left(self):
        with Session(self.engine) as opened:
            counts = {
                name: opened.scalar(select(func.count()).select_from(table))
                for name, table in RELATIONAL_METADATA.tables.items()
            }
        return {name: count for name, count in counts.items() if count}


@pytest.fixture
def home(engine, recovery):  # noqa: F811
    return Home(engine, recovery)


def test_reading_and_renaming(home):
    first = home.profile.read(home.person, RID)
    assert (first.display_name, first.email, first.weight_unit) == (
        "Person",
        EMAIL,
        None,
    )
    changed = home.profile.change(home.person, RID, display_name="  Sam Taylor ")
    assert changed.display_name == "Sam Taylor"
    assert home.profile.read(home.person, RID) == changed
    # The name that the session gives the app is the new one, too.
    current = home.sessions.current(home.here.access_token, RID)
    assert current.display_name == "Sam Taylor"
    with pytest.raises(ProfileValidationError):
        home.profile.change(home.person, RID, display_name="   ")


def test_units_change_only_how_weights_are_shown(home):
    home.onboard()
    assert home.profile.read(home.person, RID).weight_unit is ShownWeight.KILOGRAMS
    service = workouts.make_service(home.engine)
    workouts.fill(service, home.account)
    plan = select(WorkoutPlanModel.weight_unit, WorkoutPlanModel.version)
    loads = select(WorkoutPlanExerciseModel)
    before_plan, before = home.all(plan), service.overview(home.account, ZONE, RID)

    changed = home.profile.change(home.person, RID, weight_unit=ShownWeight.POUNDS)
    assert changed.weight_unit is ShownWeight.POUNDS
    assert home.all(plan) == [("lb", before_plan[0].version)]
    after = service.overview(home.account, ZONE, RID)
    assert after.plan.sessions == before.plan.sessions
    assert len(home.all(loads)) > 0
    row = home.all(
        select(
            OnboardingStateModel.unit_system,
            OnboardingStateModel.version,
            OnboardingStateModel.goals,
        )
    )[0]
    # A goal keeps the unit it was written in.
    assert row == ("imperial", 5, {"target_weight": {"value": "80", "unit": "kg"}})
    # The same choice again changes nothing, and the sign-up answers can still be read.
    home.profile.change(home.person, RID, weight_unit=ShownWeight.POUNDS)
    assert home.all(select(OnboardingStateModel.version)) == [(5,)]
    current = home.sessions.current(home.here.access_token, RID)
    assert current.onboarding_required is False


def test_a_new_password_keeps_this_phone_and_ends_the_others(home):
    home.reset.request(RequestPasswordResetCommand(EMAIL, RID))
    home.profile.change_password(home.person, OLD, NEW, RID)
    assert home.sessions.current(home.here.access_token, RID)
    with pytest.raises(AccessTokenInvalidError):
        home.sessions.current(home.other.access_token, RID)
    with pytest.raises(RefreshSessionInvalidError):
        home.sessions.refresh(RefreshCommand(home.other.refresh_token, "a", RID))
    assert home.sessions.refresh(RefreshCommand(home.here.refresh_token, "b", RID))
    with pytest.raises(InvalidCredentialsError):
        home.sign_in()
    assert home.sign_in(NEW)
    # An old reset link cannot take the account back.
    (challenge,) = home.all(select(PasswordResetChallengeModel.consumed_at))
    assert challenge.consumed_at is not None
    events = home.all(select(SecurityEventModel.event_type))
    assert ("password_changed",) in events


@pytest.mark.parametrize(
    "new", ["too short", OLD, "x" * 1025], ids=["short", "same", "long"]
)
def test_a_refused_new_password_changes_nothing(home, new):
    with pytest.raises(NewPasswordRejectedError):
        home.profile.change_password(home.person, OLD, new, RID)
    assert home.sign_in()
    assert home.sessions.current(home.other.access_token, RID)


def test_five_wrong_tries_then_fifteen_minutes(home):
    # Both doors count together.
    for left in (4, 3, 2, 1):
        with pytest.raises(PasswordIncorrectError) as wrong:
            if left % 2:
                home.profile.delete_account(home.person, "wrong", RID)
            else:
                home.profile.change_password(home.person, "wrong", NEW, RID)
        assert wrong.value.tries_left == left
    with pytest.raises(PasswordTriesExceededError) as locked:
        home.profile.delete_account(home.person, "wrong", RID)
    assert locked.value.retry_after_seconds == 900
    # Even the right password has to wait now.
    home.now += timedelta(minutes=10)
    with pytest.raises(PasswordTriesExceededError) as locked:
        home.profile.delete_account(home.person, OLD, RID)
    assert locked.value.retry_after_seconds == 300
    home.now += timedelta(minutes=5)
    with pytest.raises(PasswordIncorrectError) as wrong:
        home.profile.delete_account(home.person, "wrong", RID)
    assert wrong.value.tries_left == 4
    home.profile.change_password(home.person, OLD, NEW, RID)
    assert home.all(select(AuthenticationAttemptStateModel.id)) == []


def test_old_tries_are_forgotten(home):
    for _ in range(4):
        with pytest.raises(PasswordIncorrectError):
            home.profile.delete_account(home.person, "wrong", RID)
    home.now += timedelta(minutes=15)
    with pytest.raises(PasswordIncorrectError) as wrong:
        home.profile.delete_account(home.person, "wrong", RID)
    assert wrong.value.tries_left == 4


def test_many_wrong_tries_at_once_do_not_get_extra_ones(home):
    def attempt(_):
        try:
            home.profile.delete_account(home.person, "wrong", RID)
        except PasswordIncorrectError as error:
            return error.tries_left
        except PasswordTriesExceededError:
            return 0

    with ThreadPoolExecutor(8) as pool:
        answers = sorted(pool.map(attempt, range(12)), reverse=True)
    assert answers == [4, 3, 2, 1] + [0] * 8


def fill_every_part(home):
    """A person who really used the app."""
    home.onboard()
    world = World(home.engine)
    bank = world.task(home.account, "Call the bank", 18)
    world.move(home.account, bank, 20)
    world.water.set_day(home.account, MONDAY, [1, 2, 3], ZONE, RID)
    world.focus.save(
        home.account,
        uuid4(),
        FocusIntent(
            "Slides",
            None,
            MONDAY,
            world.now - timedelta(minutes=25),
            world.now,
            1500,
            25,
        ),
        ZONE,
        RID,
    )
    world.answer(home.account, reason=Reason.NO_TIME, note="Mine", is_reviewed=True)
    world.review.change_day(home.account, MONDAY, {"note": "Good"}, ZONE, RID)
    world.review.leave_out(home.account, "morning", True, MONDAY, ZONE, RID)
    workouts.fill(workouts.make_service(home.engine), home.account)
    programs.make_service(home.engine, programs.Clock()).create(
        home.account, programs.intent(), ZONE, "key", RID
    )
    stamp = datetime(2027, 1, 18, tzinfo=UTC)
    with home.engine.begin() as connection:
        tables = RELATIONAL_METADATA.tables
        connection.execute(
            insert(tables["account_timezones"]).values(
                user_account_id=home.account,
                timezone=ZONE,
                updated_at=stamp,
                version=1,
            )
        )
    home.reset.request(RequestPasswordResetCommand(EMAIL, RID))


def test_deleting_removes_every_trace(home, engine):  # noqa: F811
    fill_every_part(home)
    neighbour = uuid4()
    with engine.begin() as connection:
        connection.execute(
            insert(UserAccountModel).values(
                id=neighbour,
                status="active",
                display_name="Neighbour",
                email_verified_at=NOW,
                onboarding_required=False,
                authentication_epoch=0,
                created_at=NOW,
                updated_at=NOW,
            )
        )
    world = World(engine)
    world.task(neighbour, "Stays", 18)
    summary = home.profile.deletion_summary(home.person, RID)
    assert (summary.tasks, summary.workouts, summary.water_days) == (1, 1, 1)
    assert (summary.focus_minutes, summary.reviews, summary.programs) == (25, 1, 1)
    assert len(home.left()) > 20

    home.profile.delete_account(home.person, OLD, RID)

    left = home.left()
    # Only the neighbour, the events without an owner, and one goodbye email.
    assert left.pop("security_events") > 0
    assert left == {
        "user_accounts": 1,
        "plan_items": 1,
        "plan_creation_receipts": 1,
        "authentication_email_outbox": 1,
    }
    assert {row.user_account_id for row in home.all(select(SecurityEventModel.user_account_id))} == {None}
    assert ("account_deleted",) in home.all(select(SecurityEventModel.event_type))
    (mail,) = home.all(select(AuthenticationEmailOutboxModel.__table__))
    assert (mail.message_kind, mail.recipient_normalized_email) == (
        "account_deleted",
        EMAIL,
    )
    assert (mail.user_account_id, mail.status) == (None, "pending")


def test_afterwards_nobody_gets_in_and_the_address_is_free(home):
    home.profile.delete_account(home.person, OLD, RID)
    for tokens in (home.here, home.other):
        with pytest.raises(AccessTokenInvalidError):
            home.sessions.current(tokens.access_token, RID)
        with pytest.raises(RefreshSessionInvalidError):
            home.sessions.refresh(RefreshCommand(tokens.refresh_token, uuid4().hex, RID))
    with pytest.raises(InvalidCredentialsError):
        home.sign_in()
    with pytest.raises(AccessTokenInvalidError):
        home.profile.delete_account(home.person, OLD, RID)
    assert _create_account(home.factory) != home.account


def test_deleting_is_all_or_nothing(home):
    fill_every_part(home)
    before = home.left()

    class Broken:
        def encrypt_account_deleted(self, *, context):
            raise AuthenticationCryptographyError("safe test failure")

    with pytest.raises(AuthenticationCryptographyError):
        home.service(Broken()).delete_account(home.person, OLD, RID)
    assert home.left() == before


def test_two_deletes_at_once_have_one_winner(home):
    def go(_):
        try:
            home.profile.delete_account(home.person, OLD, RID)
            return "gone"
        except AccessTokenInvalidError:
            return "already"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(go, range(2))) == ["already", "gone"]
    assert home.left()["authentication_email_outbox"] == 1


def test_the_goodbye_row_goes_after_sending(home):
    home.profile.delete_account(home.person, OLD, RID)
    claim = uuid4()
    with SqlAlchemyAuthenticationUnitOfWork(home.factory, request_id=RID) as unit:
        (record,) = unit.email_outbox.claim_available(NOW, claim, 5)
        assert unit.email_outbox.remove(record.id, uuid4()) is False
        assert unit.email_outbox.mark_delivered(record.id, claim, NOW, "id") is True
        assert unit.email_outbox.remove(record.id, claim) is True
        unit.commit()
    assert home.all(select(AuthenticationEmailOutboxModel.id)) == []


def test_a_disabled_account_can_do_nothing_here(home):
    with home.engine.begin() as connection:
        connection.execute(update(UserAccountModel).values(status="disabled"))
    with pytest.raises(AccessTokenInvalidError):
        home.profile.read(home.person, RID)
    with pytest.raises(AccessTokenInvalidError):
        home.profile.delete_account(home.person, OLD, RID)
    assert len(home.all(select(RefreshSessionModel.id))) == 2


def test_migration_matches_the_models_and_can_be_reverted(home, engine):  # noqa: F811
    def differences():
        with engine.connect() as connection:
            return compare_metadata(
                MigrationContext.configure(connection), RELATIONAL_METADATA
            )

    home.profile.delete_account(home.person, OLD, RID)
    old_code = text(
        "UPDATE authentication_email_outbox SET message_kind = 'account_deleted'"
    )
    assert differences() == []
    account = _create_account(home.factory)
    home.reset.request(RequestPasswordResetCommand(EMAIL, RID))
    with bind_alembic_to_test_database(TEST_URL):
        command.downgrade(Config("alembic.ini"), "0014_review")
        kinds = home.all(select(AuthenticationEmailOutboxModel.message_kind))
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(old_code)
        command.upgrade(Config("alembic.ini"), "head")
    assert kinds == [("password_reset",)]
    assert home.all(select(UserAccountModel.id)) == [(account,)]
    with engine.begin() as connection:
        connection.execute(old_code)
    assert differences() == []
