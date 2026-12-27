"""Water against real PostgreSQL. Destructive, so guarded to the local pos_test database."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
import os

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from pydantic import SecretStr
import pytest
from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.water import WaterService
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_database_engine, dispose_database_engine
from app.infrastructure.relational import RELATIONAL_METADATA
from app.infrastructure.water import SqlAlchemyWaterUnitOfWork
from app.infrastructure.water_models import WaterDayModel
from tests.postgresql_support import (
    bind_alembic_to_test_database,
    upgrade_test_database,
)
from tests.test_onboarding_postgresql import _active_account

TEST_URL = os.environ.get("POS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    TEST_URL is None, reason="authorized PostgreSQL test URL not configured"
)
RID, ZONE, TODAY = "water-postgres", "America/New_York", date(2027, 1, 18)


class Clock:
    now = datetime(2027, 1, 18, 17, tzinfo=UTC)

    def __call__(self):
        return self.now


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
    return WaterService(
        lambda request_id: SqlAlchemyWaterUnitOfWork(factory, request_id=request_id),
        clock=clock,
    )


def rows(engine):
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(WaterDayModel))


def test_a_day_is_saved_changed_emptied_and_remembered(engine):
    account, clock = _active_account(engine), Clock()
    service = make_service(engine, clock)
    service.set_day(account, TODAY, [3, 1], ZONE, RID)
    clock.now += timedelta(minutes=5)
    view = service.set_day(account, TODAY, [1, 3, 8], ZONE, RID)
    assert view.glasses == (1, 3, 8)
    assert service.get(account, ZONE, RID) == view
    assert rows(engine) == 1
    clock.now += timedelta(days=1)
    next_day = service.get(account, ZONE, RID)
    assert (next_day.glasses, next_day.has_history) == ((), True)
    assert next_day.days[-2] == (TODAY, 3)
    service.set_day(account, TODAY + timedelta(days=1), [1], ZONE, RID)
    service.set_day(account, TODAY + timedelta(days=1), [], ZONE, RID)
    assert rows(engine) == 1


def test_a_clock_that_moves_back_still_saves(engine):
    account, clock = _active_account(engine), Clock()
    service = make_service(engine, clock)
    service.set_day(account, TODAY, [1], ZONE, RID)
    clock.now -= timedelta(minutes=5)
    assert service.set_day(account, TODAY, [1, 2], ZONE, RID).glasses == (1, 2)


def test_two_phones_at_once_make_one_row(engine):
    account = _active_account(engine)
    service = make_service(engine, Clock())
    with ThreadPoolExecutor(8) as pool:
        list(
            pool.map(
                lambda glass: service.set_day(account, TODAY, [glass], ZONE, RID),
                range(1, 9),
            )
        )
    assert rows(engine) == 1
    assert len(service.get(account, ZONE, RID).glasses) == 1


def test_accounts_are_apart_and_deleting_one_removes_its_water(engine):
    first = _active_account(engine)
    second = _active_account(engine)
    service = make_service(engine, Clock())
    service.set_day(first, TODAY, [1], ZONE, RID)
    service.set_day(second, TODAY, [1, 2], ZONE, RID)
    assert service.get(first, ZONE, RID).glasses == (1,)
    with engine.begin() as connection:
        connection.execute(delete(UserAccountModel).where(UserAccountModel.id == first))
    assert rows(engine) == 1


@pytest.mark.parametrize("mask", [0, 256, -1])
def test_the_database_refuses_an_impossible_day(engine, mask):
    account, now = _active_account(engine), Clock.now
    with pytest.raises(IntegrityError), Session(engine) as session:
        session.add(
            WaterDayModel(
                id=account,
                user_account_id=account,
                local_date=TODAY,
                glass_mask=mask,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()


def test_migration_matches_the_model_and_can_be_reverted(engine):
    def differences():
        with engine.connect() as connection:
            return compare_metadata(
                MigrationContext.configure(connection), RELATIONAL_METADATA
            )

    assert differences() == []
    before = set(inspect(engine).get_table_names())
    with bind_alembic_to_test_database(TEST_URL):
        command.downgrade(Config("alembic.ini"), "0009_programs")
        left = set(inspect(engine).get_table_names())
        command.upgrade(Config("alembic.ini"), "head")
    assert before - left == {"water_days"}
    assert differences() == []
