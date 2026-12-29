"""Workout against real PostgreSQL. Destructive, so guarded to the local pos_test database."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
import os
from uuid import uuid4

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from pydantic import SecretStr
import pytest
from sqlalchemy import delete, event, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.workouts import WorkoutService
from app.domain.workouts import (
    DayChange,
    DayChoiceKind,
    DaySetupIntent,
    RestFeeling,
    SetupChange,
    SetupExercise,
    WorkoutConflictError,
    WorkoutNotFoundError,
)
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_database_engine, dispose_database_engine
from app.infrastructure.relational import RELATIONAL_METADATA
from app.infrastructure.workout_models import (
    WorkoutDayChoiceModel,
    WorkoutSetupExerciseModel,
    WorkoutDaySetupModel,
    WorkoutEntryModel,
    WorkoutModel,
    WorkoutNextTargetModel,
    WorkoutPlanExerciseModel,
    WorkoutPlanModel,
    WorkoutPlanScheduleModel,
    WorkoutPlanSessionModel,
    WorkoutRestNoteModel,
    WorkoutSetModel,
)
from app.infrastructure.workouts import SqlAlchemyWorkoutUnitOfWork
from tests.postgresql_support import (
    bind_alembic_to_test_database,
    upgrade_test_database,
)
from tests.test_onboarding_postgresql import _active_account
from tests.test_workouts import edited, save, save_plan
from tests.workouts_support import (
    BENCH,
    MONDAY,
    PUSH_UP,
    RID,
    SQUAT,
    STEPS,
    WALK,
    ZONE,
    Clock,
    done,
    entry,
    plan_intent,
    planned,
    session,
    workout_intent,
)

TEST_URL = os.environ.get("POS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    TEST_URL is None, reason="authorized PostgreSQL test URL not configured"
)
TABLES = (
    WorkoutPlanModel,
    WorkoutPlanScheduleModel,
    WorkoutPlanSessionModel,
    WorkoutPlanExerciseModel,
    WorkoutModel,
    WorkoutEntryModel,
    WorkoutSetModel,
    WorkoutDayChoiceModel,
    WorkoutRestNoteModel,
    WorkoutNextTargetModel,
    WorkoutDaySetupModel,
    WorkoutSetupExerciseModel,
)
DAY = timedelta(days=1)


@pytest.fixture(scope="module")
def engine():
    assert TEST_URL is not None
    upgrade_test_database(TEST_URL)
    value = create_database_engine(SecretStr(TEST_URL))
    try:
        yield value
    finally:
        dispose_database_engine(value)


@pytest.fixture(autouse=True)
def empty_tables(engine):
    names = ", ".join(f'"{name}"' for name in RELATIONAL_METADATA.tables)

    def clean():
        with engine.begin() as connection:
            connection.execute(text(f"TRUNCATE TABLE {names} CASCADE"))

    clean()
    yield
    clean()


def make_service(engine, clock=None):
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    return WorkoutService(
        lambda request_id: SqlAlchemyWorkoutUnitOfWork(factory, request_id=request_id),
        clock=clock or Clock(),
    )


def counts(engine):
    with Session(engine) as opened:
        return [opened.scalar(select(func.count()).select_from(t)) for t in TABLES]


def full_workout(session_id=None):
    return workout_intent(
        MONDAY,
        entry(sets=done(12, 10, None, load=42_500)),
        entry(PUSH_UP, sets=done(15), replaces_key="dip", replaces_name="Chair dip"),
        entry(WALK, sets=done(30, distance=2_400), target_amount=30, goal_amount=30),
        entry(SQUAT, sets=(), is_skipped=True),
        note="Line one\nLine two",
        plan_session_id=session_id,
        takes_plan_turn=session_id is not None,
    )


def setup(session_id=None):
    return DaySetupIntent(
        session_id,
        time(18, 30),
        (
            SetupExercise(SetupChange.ADDED, BENCH, 3, 8, 42_500, (12, 10, 8)),
            SetupExercise(SetupChange.CHANGED, SQUAT, 4, 8),
            SetupExercise(SetupChange.LEFT_OUT, PUSH_UP, 3, 12),
        ),
    )


def fill(service, account):
    plan = save_plan(service, account).plan
    workout = save(service, account, full_workout(plan.sessions[0].id))
    service.change_days(
        account,
        (DayChange(MONDAY, DayChoiceKind.SKIPPED, plan.sessions[1].id),),
        ZONE,
        RID,
    )
    service.save_rest_note(account, MONDAY, RestFeeling.VERY_SORE, "Legs", ZONE, RID)
    service.save_next_target(account, "bench_press", 10, 45_000, ZONE, RID)
    service.save_day_setup(account, MONDAY, setup(plan.sessions[1].id), ZONE, RID)
    return plan, workout


def test_everything_round_trips(engine):
    account, service = _active_account(engine), make_service(engine)
    plan, workout = fill(service, account)
    overview = service.overview(account, ZONE, RID)
    assert overview.plan == plan
    assert overview.recent == (workout,)
    assert service.get(account, workout.id, RID) == workout
    assert workout.entries == full_workout().normalized().entries
    assert overview.choices[0].plan_session_position == 1
    assert overview.rest_notes[0].note == "Legs"
    assert overview.next_targets[0].load_grams == 45_000
    (prepared,) = overview.day_setups
    assert (prepared.start_time, prepared.exercises) == (
        time(18, 30),
        setup().exercises,
    )
    assert prepared.plan_session_id == plan.sessions[1].id

    changed = save_plan(
        service,
        account,
        edited(
            plan,
            weekdays=(2, 7),
            sessions=(
                session("Legs", *plan.sessions[1].exercises, id=plan.sessions[1].id),
                session("New", planned(BENCH), planned(PUSH_UP)),
            ),
        ),
        1,
    ).plan
    assert service.overview(account, ZONE, RID).plan == changed
    # The workout's session is gone from the plan. Its history and turn are not.
    kept = service.get(account, workout.id, RID)
    assert (kept.plan_session_id, kept.plan_session_position, kept.takes_plan_turn) == (
        None,
        0,
        True,
    )
    fixed = save(
        service,
        account,
        replace(full_workout(), note=None, entries=(entry(),)),
        workout.id,
        1,
    )
    assert service.get(account, workout.id, RID) == fixed
    assert (fixed.version, len(fixed.entries)) == (2, 1)


def test_starting_over_and_deleting_the_plan_keep_the_history(engine):
    account, clock = _active_account(engine), Clock()
    service = make_service(engine, clock)
    plan, workout = fill(service, account)
    clock.forward()
    fresh = save_plan(service, account, edited(plan), 1, start_over=True).plan
    assert (fresh.version, fresh.id != plan.id) == (1, True)
    assert service.delete_plan(account, 1, ZONE, RID).plan is None
    assert counts(engine)[:4] == [0, 0, 0, 0]
    assert service.get(account, workout.id, RID).entries == workout.entries


def test_deleting_removes_every_row(engine):
    account, service = _active_account(engine), make_service(engine)
    _, workout = fill(service, account)
    service.delete_workout(account, workout.id, RID)
    assert counts(engine)[4:7] == [0, 0, 0]
    fill_again = make_service(engine)
    save(fill_again, account, full_workout())
    with Session(engine) as opened:
        opened.execute(delete(UserAccountModel).where(UserAccountModel.id == account))
        opened.commit()
    assert counts(engine) == [0] * len(TABLES)


def test_accounts_are_kept_apart(engine):
    account, other = _active_account(engine), _active_account(engine)
    service = make_service(engine)
    _, workout = fill(service, account)
    empty = service.overview(other, ZONE, RID)
    assert (empty.plan, empty.recent, empty.choices) == (None, (), ())
    with pytest.raises(WorkoutNotFoundError):
        service.get(other, workout.id, RID)
    with pytest.raises(WorkoutConflictError):
        save(service, other, workout_intent(), workout.id)
    assert service.get(account, workout.id, RID) == workout


def test_the_same_workout_sent_at_the_same_time_is_stored_once(engine):
    account, workout_id = _active_account(engine), uuid4()
    intent = full_workout()

    def send(_):
        return save(make_service(engine), account, intent, workout_id)

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(send, range(6)))
    assert {result.version for result in results} == {1}
    assert counts(engine)[4:7] == [1, 4, 5]


def test_two_phones_making_a_plan_cannot_both_win(engine):
    account = _active_account(engine)

    def create(day):
        try:
            save_plan(make_service(engine), account, plan_intent(weekdays=(day,)))
            return "saved"
        except WorkoutConflictError:
            return "conflict"

    with ThreadPoolExecutor(4) as pool:
        results = sorted(pool.map(create, range(1, 5)))
    assert results == ["conflict"] * 3 + ["saved"]
    assert counts(engine)[0] == 1


def test_the_overview_uses_a_fixed_number_of_queries(engine):
    account, clock = _active_account(engine), Clock()
    service = make_service(engine, clock)

    def measure():
        seen = []

        def count(*_):
            seen.append(1)

        event.listen(engine, "before_cursor_execute", count)
        try:
            service.overview(account, ZONE, RID)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return len(seen)

    fill(service, account)
    few = measure()
    clock.forward(30)
    for offset in range(1, 30):
        save(service, account, workout_intent(MONDAY + offset * DAY))
    assert measure() == few <= 12


def test_history_pages_in_the_database(engine):
    account, clock = _active_account(engine), Clock()
    service = make_service(engine, clock)
    clock.forward(10)
    same = datetime(2027, 1, 18, 22, tzinfo=UTC)
    for offset in range(9):
        intent = workout_intent(MONDAY + (offset // 2) * DAY)
        if offset < 4:
            intent = replace(intent, started_at=same, finished_at=same)
        save(service, account, intent)
    seen, cursor = [], None
    for _ in range(5):
        page = service.history(account, 2, cursor, RID)
        seen += [item.id for item in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 9
    assert seen == [w.id for w in service.overview(account, ZONE, RID).recent]


def test_steps_are_kept_and_become_minutes_when_reverted(engine):
    account, service = _active_account(engine), make_service(engine)
    save_plan(service, account)
    walk = entry(STEPS, sets=done(6_400, None), target_amount=6_000, goal_amount=6_000)
    workout = save(service, account, workout_intent(MONDAY, walk))
    ahead = DaySetupIntent(
        None, None, (SetupExercise(SetupChange.ADDED, STEPS, 1, 30_000),)
    )
    service.save_day_setup(account, MONDAY, ahead, ZONE, RID)
    service.save_next_target(account, "walk_steps", 8_000, None, ZONE, RID)
    assert service.get(account, workout.id, RID).entries == workout.entries
    assert service.overview(account, ZONE, RID).day_setups[0].exercises == (
        ahead.exercises
    )
    with bind_alembic_to_test_database(TEST_URL):
        command.downgrade(Config("alembic.ini"), "0016_workout_day_setup")
        try:
            with engine.connect() as connection:
                facts = connection.execute(
                    text(
                        "SELECT e.measure_kind, e.target_amount, s.amount "
                        "FROM workout_entries e JOIN workout_sets s "
                        "ON s.workout_entry_id = e.id ORDER BY s.position"
                    )
                ).all()
                prepared = connection.execute(
                    text(
                        "SELECT measure_kind, target_amount FROM workout_setup_exercises"
                    )
                ).all()
                target = connection.scalar(
                    text("SELECT target_amount FROM workout_next_targets")
                )
        finally:
            command.upgrade(Config("alembic.ini"), "head")
    assert [tuple(row) for row in facts] == [("minutes", 60, 64), ("minutes", 60, None)]
    assert [tuple(row) for row in prepared] == [("minutes", 300)]
    assert target == 80


def test_the_database_itself_refuses_wrong_facts(engine):
    account, service = _active_account(engine), make_service(engine)
    fill(service, account)
    for statement in (
        "INSERT INTO workout_plans SELECT gen_random_uuid(), user_account_id, source_kind, goal_code, experience_code, weight_unit, rotation_from, created_at, updated_at, version FROM workout_plans",
        "UPDATE workout_sets SET amount = 0",
        "UPDATE workout_sets SET amount = 30001",
        "UPDATE workout_sets SET amount = NULL WHERE load_grams IS NOT NULL",
        "UPDATE workout_entries SET replaces_exercise_name = NULL WHERE replaces_exercise_key IS NOT NULL",
        "UPDATE workout_entries SET measure_kind = 'reps' WHERE target_load_grams IS NOT NULL",
        "UPDATE workouts SET finished_at = started_at - interval '1 minute'",
        "UPDATE workout_plan_schedules SET weekday_mask = 0",
        "UPDATE workout_rest_notes SET feeling_code = NULL, note = NULL",
        "UPDATE workout_day_choices SET choice_kind = 'maybe'",
        "UPDATE workout_next_targets SET target_amount = 0",
        "UPDATE workout_setup_exercises SET change_kind = 'done'",
        "UPDATE workout_setup_exercises SET set_count = 11",
        "UPDATE workout_setup_exercises SET set_count = 2 WHERE set_amounts IS NOT NULL",
        "UPDATE workout_setup_exercises SET set_amounts = '{12,NULL,8}' WHERE set_amounts IS NOT NULL",
        "UPDATE workout_setup_exercises SET measure_kind = 'reps' WHERE load_grams IS NOT NULL",
        "UPDATE workout_setup_exercises SET exercise_key = 'squat'",
    ):
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(text(statement))


def test_migration_matches_the_models_and_can_be_reverted(engine):
    def differences():
        with engine.connect() as connection:
            return compare_metadata(
                MigrationContext.configure(connection), RELATIONAL_METADATA
            )

    assert differences() == []
    before = set(inspect(engine).get_table_names())
    with bind_alembic_to_test_database(TEST_URL):
        command.downgrade(Config("alembic.ini"), "0010_water")
        left = set(inspect(engine).get_table_names())
        command.upgrade(Config("alembic.ini"), "head")
    assert before - left >= {model.__tablename__ for model in TABLES}
    assert differences() == []
