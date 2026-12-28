"""The Today board, undo and remove against a real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.application.notifications import PlanNotificationIntegration
from app.application.planning import PlanService
from app.application.today_board import TodayBoardService
from app.domain.planning import PlanConflictError, PlanIntent, PlanNotFoundError
from app.infrastructure.job_models import BackgroundJobModel
from app.infrastructure.planning import SqlAlchemyPlanUnitOfWork
from app.infrastructure.planning_models import PlanCreationReceiptModel, PlanItemModel
from tests.test_onboarding_postgresql import NOW, _active_account
from tests.test_planning_postgresql import (  # noqa: F401
    empty_tables,
    engine,
    pytestmark,
)

TODAY = NOW.date()


def service(engine):  # noqa: F811
    factory = sessionmaker(engine, expire_on_commit=False)
    return PlanService(
        lambda request_id: SqlAlchemyPlanUnitOfWork(factory, request_id=request_id),
        clock=lambda: NOW,
        integration=PlanNotificationIntegration(),
    )


def make(plans, account, key, day=TODAY, **changes):
    return plans.create(account, PlanIntent(key, day, "UTC", **changes), key, "test")


def job_states(engine, item):  # noqa: F811
    with Session(engine) as session:
        return sorted(
            session.scalars(
                select(BackgroundJobModel.state).where(
                    BackgroundJobModel.payload["plan_item_id"].astext == str(item.id)
                )
            )
        )


def test_board_reads_only_this_account(engine):  # noqa: F811
    account, other = _active_account(engine), _active_account(engine)
    plans = service(engine)
    first = make(plans, account, "a")
    done = make(plans, account, "b", TODAY - timedelta(days=2))
    plans.complete(account, done.id, 1, "test")
    old = make(plans, account, "c", TODAY - timedelta(days=2))
    ancient = make(plans, account, "d", TODAY - timedelta(days=90))
    make(plans, other, "e")
    make(plans, other, "f", TODAY - timedelta(days=1))
    board = TodayBoardService(plans).get(account, "UTC", "test")
    assert board.items == (first,)
    assert [(day.item_count, day.completed_count) for day in board.days] == [
        (0, 0),
        (0, 0),
        (0, 0),
        (0, 0),
        (2, 1),
        (0, 0),
        (1, 0),
    ]
    assert board.earlier == (old, ancient) and board.earlier_count == 2


def test_undo_plans_the_reminder_again_and_remove_cancels_it(engine):  # noqa: F811
    account, plans = _active_account(engine), service(engine)
    start = NOW + timedelta(hours=1)
    item = make(plans, account, "timed", start.date(), scheduled_start_at=start)
    assert job_states(engine, item) == ["pending"]
    done = plans.complete(account, item.id, 1, "test")
    assert job_states(engine, item) == ["cancelled"]
    back = plans.reopen(account, item.id, done.version, False, "test")
    assert job_states(engine, item) == ["cancelled", "pending"]
    plans.remove(account, item.id, back.version, "test")
    assert job_states(engine, item) == ["cancelled", "cancelled"]
    with Session(engine) as session:
        for model in (PlanItemModel, PlanCreationReceiptModel):
            assert session.scalar(select(func.count()).select_from(model)) == 0


def test_an_inbox_message_outlives_its_item(engine):  # noqa: F811
    account, plans = _active_account(engine), service(engine)
    item = make(plans, account, "noted")
    with engine.connect() as connection:
        rule = connection.scalar(
            text(
                "SELECT confdeltype FROM pg_constraint WHERE contype = 'f' "
                "AND conrelid = 'notifications'::regclass "
                "AND confrelid = 'plan_items'::regclass"
            )
        )
    assert rule in ("n", b"n")
    plans.remove(account, item.id, 1, "test")


def test_two_phones_remove_once(engine):  # noqa: F811
    account = _active_account(engine)
    item = make(service(engine), account, "shared")

    def attempt(_):
        try:
            service(engine).remove(account, item.id, 1, "test")
            return "removed"
        except (PlanNotFoundError, PlanConflictError):
            return "gone"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["gone", "removed"]


@pytest.mark.parametrize("changes", [{"is_priority": True}, {"is_priority": False}])
def test_undo_restores_the_priority(engine, changes):  # noqa: F811
    account, plans = _active_account(engine), service(engine)
    item = make(plans, account, "p", **changes)
    done = plans.complete(account, item.id, 1, "test")
    back = plans.reopen(account, item.id, done.version, changes["is_priority"], "test")
    assert back.intent == item.intent
    assert plans.get(account, item.id, "test") == back
