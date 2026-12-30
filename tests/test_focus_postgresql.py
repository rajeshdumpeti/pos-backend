"""Focus against real PostgreSQL. Destructive, so guarded to the local pos_test database."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
import pytest
from sqlalchemy import delete, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.focus import FocusService
from app.domain.focus import FocusConflictError, FocusIntent, FocusNotFoundError
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.focus import SqlAlchemyFocusUnitOfWork
from app.infrastructure.focus_models import FocusRoundModel
from app.infrastructure.relational import RELATIONAL_METADATA
from tests.postgresql_support import bind_alembic_to_test_database
from tests.test_onboarding_postgresql import _active_account
from tests.test_today_board_postgresql import make, service as plan_service
from tests.test_water_postgresql import (  # noqa: F401
    TEST_URL,
    empty_tables,
    engine,
    pytestmark,
)

RID, ZONE, TODAY = "focus-postgres", "America/New_York", date(2027, 1, 18)
NOW = datetime(2027, 1, 18, 17, tzinfo=UTC)


def focus(engine):  # noqa: F811
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    return FocusService(
        lambda request_id: SqlAlchemyFocusUnitOfWork(factory, request_id=request_id),
        clock=lambda: NOW,
    )


def intent(title="Practice guitar", minutes=25, ago=60, day=TODAY, item=None):
    start = NOW - timedelta(minutes=ago)
    return FocusIntent(
        title, item, day, start, start + timedelta(minutes=minutes), minutes * 60, 25
    )


def rows(engine):  # noqa: F811
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(FocusRoundModel))


def test_rounds_are_saved_corrected_summed_and_deleted(engine):  # noqa: F811
    account, store = _active_account(engine), focus(engine)
    first, second = uuid4(), uuid4()
    store.save(account, first, intent(None), ZONE, RID)
    store.save(account, second, intent("Read", 10, 20), ZONE, RID)
    view = store.save(account, first, intent("Guitar"), ZONE, RID)
    assert view == store.get(account, ZONE, RID)
    assert [item.id for item in view.rounds] == [second, first]
    assert view.recent_titles == ("Read", "Guitar")
    assert (view.days[-1].focused_seconds, view.days[-1].round_count) == (2100, 2)
    assert store.delete(account, first, ZONE, RID).days[-1].focused_seconds == 600
    with pytest.raises(FocusNotFoundError):
        store.delete(account, first, ZONE, RID)


def test_the_same_round_from_a_bad_line_is_one_row(engine):  # noqa: F811
    account, store, round_id = _active_account(engine), focus(engine), uuid4()
    with ThreadPoolExecutor(8) as pool:
        list(
            pool.map(
                lambda _: store.save(account, round_id, intent(), ZONE, RID), range(8)
            )
        )
    assert rows(engine) == 1


def test_a_deleted_task_leaves_its_time(engine):  # noqa: F811
    account, store, plans = (
        _active_account(engine),
        focus(engine),
        plan_service(engine),
    )
    item = make(plans, account, "send-the-report")
    view = store.save(account, uuid4(), intent("Send", item=item.id), ZONE, RID)
    assert view.rounds[0].intent.plan_item_id == item.id
    assert view.recent_titles == ()
    plans.remove(account, item.id, 1, "test")
    left = store.get(account, ZONE, RID).rounds[0].intent
    assert (left.plan_item_id, left.focused_seconds) == (None, 1500)


def test_accounts_are_apart(engine):  # noqa: F811
    first, second = _active_account(engine), _active_account(engine)
    store, round_id = focus(engine), uuid4()
    store.save(first, round_id, intent(), ZONE, RID)
    foreign = make(plan_service(engine), first, "Private")
    with pytest.raises(FocusConflictError):
        store.save(second, round_id, intent("Mine"), ZONE, RID)
    view = store.save(second, uuid4(), intent(item=foreign.id), ZONE, RID)
    assert view.rounds[0].intent.plan_item_id is None
    assert store.get(first, ZONE, RID).rounds[0].intent.title == "Practice guitar"
    with engine.begin() as connection:
        connection.execute(delete(UserAccountModel).where(UserAccountModel.id == first))
    assert rows(engine) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"focused_seconds": 59},
        {"focused_seconds": 14_401},
        {"planned_minutes": 0},
        {"title": ""},
        {"ended_at": NOW - timedelta(days=1)},
        {"updated_at": NOW - timedelta(days=1)},
    ],
)
def test_the_database_refuses_an_impossible_round(engine, change):  # noqa: F811
    values = {
        "id": uuid4(),
        "user_account_id": _active_account(engine),
        "title": None,
        "local_date": TODAY,
        "started_at": NOW - timedelta(minutes=25),
        "ended_at": NOW,
        "focused_seconds": 1500,
        "planned_minutes": 25,
        "created_at": NOW,
        "updated_at": NOW,
        **change,
    }
    with pytest.raises(IntegrityError), Session(engine) as session:
        session.add(FocusRoundModel(**values))
        session.commit()


def test_migration_matches_the_model_and_can_be_reverted(engine):  # noqa: F811
    def differences():
        with engine.connect() as connection:
            return compare_metadata(
                MigrationContext.configure(connection), RELATIONAL_METADATA
            )

    assert differences() == []
    before = set(inspect(engine).get_table_names())
    with bind_alembic_to_test_database(TEST_URL):
        command.downgrade(Config("alembic.ini"), "0011_workout")
        left = set(inspect(engine).get_table_names())
        command.upgrade(Config("alembic.ini"), "head")
    # Newer revisions are taken back on the way.
    assert before - left == {
        "focus_rounds",
        "plan_item_moves",
        "review_weeks",
        "review_days",
        "review_left_out",
        "workout_day_setups",
        "workout_setup_exercises",
        "food_settings",
        "food_entries",
        "food_own_foods",
        "food_saved_meals",
        "food_products",
    }
    assert differences() == []
