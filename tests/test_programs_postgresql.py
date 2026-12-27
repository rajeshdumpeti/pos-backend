"""Programs against real PostgreSQL. Destructive, so guarded to the local pos_test database."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import time
import os
from uuid import uuid4

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from pydantic import SecretStr
import pytest
from sqlalchemy import event, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.programs import DayLog, HabitEdit, ProgramEdit, ProgramService
from app.domain.programs import (
    Mood,
    ProgramAlreadyActiveError,
    ProgramConflictError,
    ProgramStatus,
)
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_database_engine, dispose_database_engine
from app.infrastructure.program_models import (
    ProgramDayEntryModel,
    ProgramDayModel,
    ProgramHabitModel,
    ProgramHabitTargetModel,
    ProgramModel,
    ProgramPauseModel,
)
from app.infrastructure.programs import SqlAlchemyProgramUnitOfWork
from app.infrastructure.relational import RELATIONAL_METADATA
from tests.postgresql_support import (
    bind_alembic_to_test_database,
    upgrade_test_database,
)
from tests.programs_support import START, ZONE, Clock, habit, intent
from tests.test_onboarding_postgresql import _active_account

TEST_URL = os.environ.get("POS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    TEST_URL is None, reason="authorized PostgreSQL test URL not configured"
)
RID = "programs-postgres"
TABLES = (
    ProgramModel,
    ProgramHabitModel,
    ProgramHabitTargetModel,
    ProgramPauseModel,
    ProgramDayModel,
    ProgramDayEntryModel,
)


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


def make_service(engine, clock):
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    return ProgramService(
        lambda request_id: SqlAlchemyProgramUnitOfWork(factory, request_id=request_id),
        clock=clock,
    )


def ordered(view):
    """An edit moves habits, so earlier days read back in the new habit order."""
    days = tuple(
        replace(day, entries=tuple(sorted(day.entries, key=lambda e: str(e.habit_id))))
        for day in view.program.days
    )
    return replace(view, program=replace(view.program, days=days))


def counts(engine):
    with Session(engine) as session:
        return [session.scalar(select(func.count()).select_from(t)) for t in TABLES]


def test_a_program_round_trips_through_every_operation(engine):
    account, clock = _active_account(engine), Clock()
    service = make_service(engine, clock)
    view = service.create(account, intent(), ZONE, "key", RID)
    assert service.get(account, view.program.id, ZONE, RID) == view
    ids = [item.id for item in view.program.active_habits]
    logged = service.log_day(
        account,
        view.program.id,
        START,
        DayLog(((ids[2], True), (ids[3], False)), "Eggs", Mood.OKAY, True),
        ZONE,
        RID,
    )
    assert service.get(account, view.program.id, ZONE, RID) == logged
    clock.forward()
    service.log_day(
        account, view.program.id, clock.day, DayLog(((ids[3], True),)), ZONE, RID
    )
    current = service.get(account, view.program.id, ZONE, RID).program
    edited = service.edit(
        account,
        current.id,
        current.version,
        ProgramEdit(
            "Changed",
            time(20, 15),
            (
                HabitEdit(ids[3], replace(current.habits[3].intent, points=4)),
                HabitEdit(None, habit("New", 6, reminder_time=time(8, 5))),
            ),
        ),
        ZONE,
        RID,
    )
    assert ordered(service.get(account, current.id, ZONE, RID)) == ordered(edited)
    assert edited.program.day_on(START).score == logged.program.day_on(START).score
    assert edited.program.day_on(clock.day).score == 4
    paused = service.pause(account, current.id, edited.program.version, ZONE, RID)
    assert service.get(account, current.id, ZONE, RID) == paused
    clock.forward(2)
    resumed = service.resume(account, current.id, paused.program.version, ZONE, RID)
    assert service.get(account, current.id, ZONE, RID) == resumed
    assert len(resumed.program.pauses) == 1
    ended = service.end(account, current.id, resumed.program.version, ZONE, RID)
    overview = service.overview(account, ZONE, RID)
    assert overview.current is None
    assert overview.past[0].program == ended.program
    service.delete(account, current.id, RID)
    assert counts(engine) == [0] * len(TABLES)


def test_parallel_creation_makes_one_program(engine):
    account, clock = _active_account(engine), Clock()

    def create(key):
        try:
            return make_service(engine, clock).create(account, intent(), ZONE, key, RID)
        except ProgramAlreadyActiveError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        same = list(pool.map(create, ["same", "same"]))
    assert same[0].program.id == same[1].program.id
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(create, ["a", "b"])) == [None, None]
    assert counts(engine)[0] == 1


def test_parallel_taps_on_different_habits_both_survive(engine):
    account, clock = _active_account(engine), Clock()
    view = make_service(engine, clock).create(account, intent(), ZONE, "key", RID)
    ids = [item.id for item in view.program.active_habits]

    def tap(habit_id):
        make_service(engine, clock).log_day(
            account, view.program.id, START, DayLog(((habit_id, True),)), ZONE, RID
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(tap, ids))
    day = (
        make_service(engine, clock)
        .get(account, view.program.id, ZONE, RID)
        .program.day_on(START)
    )
    assert [entry.is_done for entry in day.entries] == [True] * 4


def test_parallel_pauses_have_one_winner(engine):
    account, clock = _active_account(engine), Clock()
    view = make_service(engine, clock).create(account, intent(), ZONE, "key", RID)

    def pause(_):
        try:
            return make_service(engine, clock).pause(
                account, view.program.id, 1, ZONE, RID
            )
        except ProgramConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [result for result in pool.map(pause, range(2)) if result]
    assert len(results) == 1
    assert results[0].status is ProgramStatus.PAUSED


def test_the_database_itself_allows_one_open_program_and_no_empty_target(engine):
    account, clock = _active_account(engine), Clock()
    view = make_service(engine, clock).create(account, intent(), ZONE, "key", RID)
    with Session(engine) as session:
        row = session.get(ProgramModel, view.program.id)
        values = {c.name: getattr(row, c.name) for c in ProgramModel.__table__.columns}
        session.add(
            ProgramModel(**{**values, "id": uuid4(), "creation_key_digest": "x"})
        )
        with pytest.raises(IntegrityError):
            session.commit()
    with Session(engine) as session:
        session.add(
            ProgramHabitTargetModel(
                id=uuid4(),
                program_habit_id=view.program.habits[0].id,
                from_week=9,
                target_amount=None,
                target_time=None,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_deleting_an_account_removes_its_programs_and_no_others(engine):
    clock = Clock()
    first, second = _active_account(engine), _active_account(engine)
    service = make_service(engine, clock)
    for account in (first, second):
        view = service.create(account, intent(), ZONE, "key", RID)
        service.log_day(
            account, view.program.id, START, DayLog(food_note="Eggs"), ZONE, RID
        )
    with Session(engine) as session:
        session.delete(session.get(UserAccountModel, first))
        session.commit()
    assert service.overview(first, ZONE, RID).current is None
    assert service.overview(second, ZONE, RID).current is not None
    assert counts(engine)[0] == 1


def test_reading_takes_a_fixed_number_of_queries(engine):
    account, clock = _active_account(engine), Clock()
    service = make_service(engine, clock)
    view = service.create(account, intent(), ZONE, "key", RID)
    seen = []

    def count():
        seen.clear()
        service.overview(account, ZONE, RID)
        return len([s for s in seen if s.lstrip().upper().startswith("SELECT")])

    def note(_connection, _cursor, statement, *_):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", note)
    try:
        before = count()
        for _ in range(5):
            service.log_day(
                account, view.program.id, clock.day, DayLog(mood=Mood.GOOD), ZONE, RID
            )
            clock.forward()
        assert count() == before
    finally:
        event.remove(engine, "before_cursor_execute", note)


def test_migration_matches_the_models_and_can_be_reverted(engine):
    def differences():
        with engine.connect() as connection:
            return compare_metadata(
                MigrationContext.configure(connection), RELATIONAL_METADATA
            )

    assert differences() == []
    before = set(inspect(engine).get_table_names())
    with bind_alembic_to_test_database(TEST_URL):
        command.downgrade(Config("alembic.ini"), "0008_notification_inbox")
        left = set(inspect(engine).get_table_names())
        command.upgrade(Config("alembic.ini"), "head")
    assert before - left >= {model.__tablename__ for model in TABLES}
    assert differences() == []
