"""Review against real PostgreSQL. Destructive, so guarded to the local pos_test database."""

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
from app.application.planning import PlanService
from app.application.review import ReviewService
from app.application.water import WaterService
from app.domain.focus import FocusIntent
from app.domain.planning import PlanIntent
from app.domain.review import Change, ChangeKind, Reason
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.focus import SqlAlchemyFocusUnitOfWork
from app.infrastructure.planning import SqlAlchemyPlanUnitOfWork
from app.infrastructure.relational import RELATIONAL_METADATA
from app.infrastructure.review import SqlAlchemyReviewUnitOfWork
from app.infrastructure.review_models import (
    ReviewDayModel,
    ReviewLeftOutModel,
    ReviewWeekModel,
)
from app.infrastructure.water import SqlAlchemyWaterUnitOfWork
from tests.postgresql_support import bind_alembic_to_test_database
from tests.test_onboarding_postgresql import _active_account
from tests.test_water_postgresql import (  # noqa: F401
    TEST_URL,
    empty_tables,
    engine,
    pytestmark,
)

RID, ZONE, MONDAY = "review-postgres", "America/New_York", date(2027, 1, 18)


class World:
    """All parts on one clock and one database, as in the running app."""

    def __init__(self, engine):  # noqa: F811
        self.now = datetime(2027, 1, 18, 14, tzinfo=UTC)
        factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)

        def of(unit):
            return lambda request_id: unit(factory, request_id=request_id)

        def clock():
            return self.now

        self.plans = PlanService(of(SqlAlchemyPlanUnitOfWork), clock=clock)
        self.water = WaterService(of(SqlAlchemyWaterUnitOfWork), clock=clock)
        self.focus = FocusService(of(SqlAlchemyFocusUnitOfWork), clock=clock)
        self.review = ReviewService(
            of(SqlAlchemyReviewUnitOfWork),
            with_water=True,
            with_focus=True,
            clock=clock,
        )

    def at(self, day, hour=9, minute=0):
        """New York time. The offset is five hours in January."""
        local = datetime(2027, 1, day, hour, minute, tzinfo=UTC)
        self.now = local + timedelta(hours=5)

    def task(self, account, title, day):
        intent = PlanIntent(title, date(2027, 1, day), ZONE)
        return self.plans.create(account, intent, uuid4().hex, RID)

    def move(self, account, item, day):
        return self.plans.update(
            account,
            item.id,
            item.version,
            {"scheduled_for_date": date(2027, 1, day)},
            RID,
        )

    def week(self, account, start=MONDAY):
        return self.review.week(account, start, ZONE, RID)

    def answer(self, account, start=MONDAY, **changes):
        return self.review.change_week(account, start, changes, ZONE, RID)


def test_a_real_week_from_monday_to_the_week_after(engine):  # noqa: F811
    account, world = _active_account(engine), World(engine)
    world.at(18)
    bank = world.task(account, "Call the bank", 18)
    report = world.task(account, "Send the report", 18)
    world.plans.complete(account, report.id, 1, RID)
    world.water.set_day(account, MONDAY, [1, 2, 3], ZONE, RID)
    world.focus.save(
        account,
        uuid4(),
        FocusIntent(
            "Slides",
            None,
            MONDAY,
            world.now,
            world.now + timedelta(minutes=25),
            1500,
            25,
        ),
        ZONE,
        RID,
    )
    for today, to in ((18, 20), (20, 21), (21, 23)):
        world.at(today, 20)
        bank = world.move(account, bank, to)
    world.at(24, 19)
    # Late on Sunday evening it is Monday in UTC. It still belongs to this week.
    late = world.task(account, "Late one", 24)
    world.at(24, 23, 30)
    world.plans.complete(account, late.id, 1, RID)

    week = world.week(account)
    assert [(task.item.intent.title, len(task.path)) for task in week.tasks] == [
        ("Send the report", 0),
        ("Call the bank", 4),
        ("Late one", 0),
    ]
    assert week.water == ((MONDAY, 3),)
    assert (week.focus[0].focused_seconds, week.focus_top.title) == (1500, "Slides")
    assert week.has_earlier is False
    assert world.week(account, date(2027, 1, 11)).tasks == ()

    # Yes to the change: the app moves the task, then says so.
    bank = world.move(account, bank, 25)
    done = world.answer(
        account,
        reason=Reason.NO_TIME,
        reason_item_id=bank.id,
        change=Change(ChangeKind.PLAN, "Call the bank", bank.id),
        is_reviewed=True,
    )
    (stuck,) = [task for task in done.tasks if task.path]
    assert [day.day for day in stuck.path] == [18, 20, 21, 23]
    assert stuck.item.intent.scheduled_for_date == date(2027, 1, 25)

    world.at(25, 10)
    world.plans.complete(account, bank.id, bank.version, RID)
    after = world.week(account, date(2027, 1, 25))
    assert after.before.review.change.title == "Call the bank"
    assert after.before.change_item.completed_at == world.now
    # The decision is not a delay in the new week either.
    assert [task.path for task in after.tasks] == [()]
    assert after.has_earlier is True


def test_a_task_that_left_the_week_is_still_part_of_it(engine):  # noqa: F811
    account, world = _active_account(engine), World(engine)
    item = world.task(account, "Fix the shelf", 19)
    world.at(19, 20)
    item = world.move(account, item, 22)
    world.at(22, 20)
    world.move(account, item, 27)
    (task,) = world.week(account).tasks
    assert [day.day for day in task.path] == [19, 22, 27]


def test_busy_times_of_the_coming_days(engine):  # noqa: F811
    account, world = _active_account(engine), World(engine)
    start = datetime(2027, 1, 25, 14, 30, tzinfo=UTC)
    world.plans.create(
        account,
        PlanIntent("Dentist", date(2027, 1, 25), "UTC", start, None),
        "dentist",
        RID,
    )
    world.task(account, "No time given", 25)
    world.at(24)
    first, *others = world.week(account).coming
    assert (first.local_date, [one.start_at for one in first.busy]) == (
        date(2027, 1, 25),
        [start],
    )
    assert [day.busy for day in others] == [()] * 6


def test_the_past_can_be_corrected(engine):  # noqa: F811
    account, world = _active_account(engine), World(engine)
    item = world.task(account, "Water the plants", 18)
    world.at(20)
    world.water.set_day(
        account, date(2027, 1, 19), [1, 2], ZONE, RID, is_correction=True
    )
    when = datetime(2027, 1, 18, 20, tzinfo=UTC)
    world.plans.complete(account, item.id, 1, RID, when)
    week = world.week(account)
    assert week.tasks[0].item.completed_at == when
    assert week.water == ((date(2027, 1, 19), 2),)


def test_answers_stay_when_the_task_goes(engine):  # noqa: F811
    account, world = _active_account(engine), World(engine)
    item = world.task(account, "Call the bank", 18)
    world.answer(
        account,
        reason=Reason.NOT_IMPORTANT,
        reason_item_id=item.id,
        change=Change(ChangeKind.LET_GO, "Call the bank", item.id),
        is_reviewed=True,
    )
    world.plans.remove(account, item.id, 1, RID)
    review = world.week(account).review
    assert (review.change.kind, review.change.title) == (
        ChangeKind.LET_GO,
        "Call the bank",
    )
    assert (review.reason, review.reason_item_id) == (Reason.NOT_IMPORTANT, None)


def test_two_answers_at_once_are_both_kept(engine):  # noqa: F811
    account, world = _active_account(engine), World(engine)
    with ThreadPoolExecutor(8) as pool:
        list(
            pool.map(
                lambda n: (
                    world.answer(account, note="Mine")
                    if n % 2
                    else world.answer(account, observation="morning")
                ),
                range(8),
            )
        )
    review = world.week(account).review
    assert (review.note, review.observation) == ("Mine", "morning")


def test_accounts_are_apart_and_deleting_one_removes_its_answers(engine):  # noqa: F811
    first, second, world = (
        _active_account(engine),
        _active_account(engine),
        World(engine),
    )
    world.task(first, "Private", 18)
    world.answer(first, note="Private")
    world.review.change_day(first, MONDAY, {"good_title": "Private"}, ZONE, RID)
    world.review.leave_out(first, "morning", True, MONDAY, ZONE, RID)
    other = world.week(second)
    assert (other.tasks, other.review, other.days, other.left_out) == ((), None, (), ())
    with engine.begin() as connection:
        connection.execute(delete(UserAccountModel).where(UserAccountModel.id == first))
    with Session(engine) as session:
        for model in (ReviewWeekModel, ReviewDayModel, ReviewLeftOutModel):
            assert session.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize(
    "change",
    [
        {"week_start": date(2027, 1, 19)},
        {"proud_key": "task:1"},
        {"reason_code": "lazy"},
        {"change_kind": "plan"},
        {"change_title": "Words without a change"},
    ],
)
def test_the_database_refuses_an_impossible_answer(engine, change):  # noqa: F811
    now = datetime(2027, 1, 18, tzinfo=UTC)
    values = {
        "id": uuid4(),
        "user_account_id": _active_account(engine),
        "week_start": MONDAY,
        "created_at": now,
        "updated_at": now,
        **change,
    }
    with pytest.raises(IntegrityError), Session(engine) as session:
        session.add(ReviewWeekModel(**values))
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
        command.downgrade(Config("alembic.ini"), "0013_plan_item_moves")
        left = set(inspect(engine).get_table_names())
        command.upgrade(Config("alembic.ini"), "head")
    # Newer revisions are taken back on the way.
    assert before - left == {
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
