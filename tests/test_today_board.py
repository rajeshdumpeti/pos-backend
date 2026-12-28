"""Undo, remove and the Today board: rules and HTTP contract with synthetic data."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from app.application.today_board import MAX_EARLIER, MAX_ITEMS, TodayBoardService
from app.domain.planning import (
    PlanConflictError,
    PlanIntent,
    PlanNotFoundError,
    PlanValidationError,
)
from app.infrastructure.planning import SafePlanDiagnostic
from tests.planning_support import NOW, fixture
from tests.test_planning_api import HEADERS, client_fixture

TODAY = NOW.date()


def make(plans, account, title="Synthetic", day=TODAY, **changes):
    return plans.create(
        account,
        PlanIntent(title, day, "UTC", **changes),
        f"key-{uuid4()}",
        "test",
    )


class Reminders:
    def __init__(self):
        self.changes, self.removals = [], []

    def prepare(self, unit, owner):
        pass

    def changed(self, unit, previous, item, now):
        self.changes.append(item)

    def removed(self, unit, item, now):
        self.removals.append(item.id)


def test_undo_brings_an_item_back_as_it_was_and_is_safe_to_repeat():
    account, *_, plans = fixture()
    plans.integration = Reminders()
    item = make(plans, account, is_priority=True)
    done = plans.complete(account, item.id, 1, "test")
    assert done.intent.is_priority is False
    back = plans.reopen(account, item.id, done.version, True, "test")
    assert back.completed_at is None and back.intent == item.intent
    assert back.version == 3
    assert plans.integration.changes[-1] == back
    # The first answer may have been lost: the same call answers with the open item.
    assert plans.reopen(account, item.id, done.version, True, "test") == back
    again = plans.complete(account, item.id, back.version, "test")
    with pytest.raises(PlanConflictError):
        plans.reopen(account, item.id, done.version, True, "test")
    assert again.completed_at is not None


def test_remove_deletes_only_what_was_seen_and_stops_its_reminder():
    account, *_, store, plans = fixture()
    plans.integration = Reminders()
    item = make(plans, account)
    changed = plans.update(account, item.id, 1, {"title": "Newer"}, "test")
    with pytest.raises(PlanConflictError):
        plans.remove(account, item.id, 1, "test")
    assert store.items[item.id] == changed
    with pytest.raises(PlanNotFoundError):
        plans.remove(uuid4(), item.id, changed.version, "test")
    plans.remove(account, item.id, changed.version, "test")
    assert item.id not in store.items
    assert plans.integration.removals == [item.id]
    with pytest.raises(PlanNotFoundError):
        plans.remove(account, item.id, changed.version, "test")


def test_board_lists_today_counts_seven_days_and_finds_what_is_still_open():
    account, *_, plans = fixture()
    later = make(plans, account, "Later")
    first = make(plans, account, "First", scheduled_start_at=NOW.replace(tzinfo=UTC))
    done = make(plans, account, "Done")
    plans.complete(account, done.id, 1, "test")
    for back in (1, 3, 6, 7, 40):
        make(plans, account, f"Open {back}", TODAY - timedelta(days=back))
    old = make(plans, account, "Old done", TODAY - timedelta(days=1))
    plans.complete(account, old.id, 1, "test")
    make(plans, account, "Tomorrow", TODAY + timedelta(days=1))
    make(plans, uuid4(), "Somebody else")

    board = TodayBoardService(plans).get(account, "UTC", "test")
    assert [item.id for item in board.items] == [first.id, later.id, done.id]
    assert (board.item_count, board.completed_count) == (3, 1)
    assert [day.local_date for day in board.days] == [
        TODAY - timedelta(days=back) for back in range(6, -1, -1)
    ]
    assert [(day.item_count, day.completed_count) for day in board.days] == [
        (1, 0),
        (0, 0),
        (0, 0),
        (1, 0),
        (0, 0),
        (2, 1),
        (3, 1),
    ]
    assert [item.intent.title for item in board.earlier] == [
        "Open 1",
        "Open 3",
        "Open 6",
        "Open 7",
        "Open 40",
    ]
    assert board.earlier_count == 5


def test_board_is_bounded_but_its_counts_are_true():
    account, *_, plans = fixture()
    for _ in range(MAX_ITEMS + 5):
        make(plans, account)
    for _ in range(MAX_EARLIER + 3):
        make(plans, account, day=TODAY - timedelta(days=2))
    board = TodayBoardService(plans).get(account, "UTC", "test")
    assert (len(board.items), board.item_count) == (MAX_ITEMS, MAX_ITEMS + 5)
    assert (len(board.earlier), board.earlier_count) == (MAX_EARLIER, MAX_EARLIER + 3)
    assert board.days[-1].item_count == MAX_ITEMS + 5


def test_board_day_follows_the_timezone_across_midnight_and_clock_changes():
    account, *_, plans = fixture()
    service = TodayBoardService(plans)
    plans.clock = lambda: datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert service.get(account, "America/New_York", "t").local_date == date(2026, 11, 1)
    assert service.get(account, "America/Los_Angeles", "t").local_date == date(
        2026, 10, 31
    )
    days = service.get(account, "America/New_York", "t").days
    assert len({day.local_date for day in days}) == 7
    with pytest.raises(PlanValidationError):
        service.get(account, "Nowhere/City", "t")


def test_api_undo_remove_and_board():
    client, *_ = client_fixture()
    zone = {"timezone": "America/New_York"}
    empty = client.get("/api/v1/today/board", headers=HEADERS, params=zone)
    assert empty.status_code == 200 and empty.headers["cache-control"] == "no-store"
    today = empty.json()["local_date"]
    assert empty.json()["items"] == [] and len(empty.json()["days"]) == 7
    created = client.post(
        "/api/v1/plan/items",
        headers=HEADERS,
        json={
            "title": "Synthetic",
            "scheduled_for_date": today,
            "timezone": "America/New_York",
        },
    ).json()
    path = f"/api/v1/plan/items/{created['id']}"
    done = client.post(
        f"{path}/complete", headers=HEADERS, json={"expected_version": 1}
    ).json()
    board = client.get("/api/v1/today/board", headers=HEADERS, params=zone).json()
    assert board["items"] == [done]
    assert board["days"][-1] == {
        "local_date": today,
        "item_count": 1,
        "completed_count": 1,
    }
    back = client.post(
        f"{path}/reopen",
        headers=HEADERS,
        json={"expected_version": 2, "is_priority": True},
    )
    assert back.status_code == 200
    assert back.json()["completed_at"] is None and back.json()["is_priority"] is True
    stale = client.delete(path, headers=HEADERS, params={"expected_version": 1})
    assert stale.status_code == 409
    removed = client.delete(path, headers=HEADERS, params={"expected_version": 3})
    assert removed.status_code == 204 and removed.content == b""
    assert removed.headers["cache-control"] == "no-store"
    again = client.delete(path, headers=HEADERS, params={"expected_version": 3})
    assert again.status_code == 404


@pytest.mark.parametrize(
    "method,path,extra",
    [
        ("get", "/api/v1/today/board", {}),
        ("get", "/api/v1/today/board", {"params": {"timezone": "Nowhere"}}),
        (
            "get",
            "/api/v1/today/board",
            {"params": {"timezone": "UTC", "account_id": "x"}},
        ),
        ("delete", f"/api/v1/plan/items/{uuid4()}", {}),
        (
            "delete",
            f"/api/v1/plan/items/{uuid4()}",
            {"params": {"expected_version": 0}},
        ),
        (
            "post",
            f"/api/v1/plan/items/{uuid4()}/reopen",
            {"json": {"expected_version": 1, "is_priority": "yes"}},
        ),
    ],
)
def test_api_refuses_unclear_requests(method, path, extra):
    client, *_ = client_fixture()
    response = getattr(client, method)(path, headers=HEADERS, **extra)
    assert response.status_code == 422
    assert response.json()["code"] == "request_validation_failed"


def test_api_needs_a_session():
    client, *_ = client_fixture()
    assert (
        client.get("/api/v1/today/board", params={"timezone": "UTC"}).status_code == 401
    )
    path = f"/api/v1/plan/items/{uuid4()}"
    assert client.delete(path, params={"expected_version": 1}).status_code == 401
    assert (
        client.post(f"{path}/reopen", json={"expected_version": 1}).status_code == 401
    )


def test_logs_carry_no_content(caplog):
    account, *_, plans = fixture()
    plans.diagnostic = SafePlanDiagnostic()
    with caplog.at_level("INFO", logger="pos.planning.persistence"):
        item = make(plans, account, "Private words")
        done = plans.complete(account, item.id, 1, "test")
        plans.reopen(account, item.id, done.version, False, "test")
        TodayBoardService(plans).get(account, "UTC", "test")
        plans.remove(account, item.id, 3, "test")
    assert {record.operation for record in caplog.records} >= {
        "plan_item_reopen",
        "today_board_read",
        "plan_item_remove",
    }
    for record in caplog.records:
        assert "Private" not in str(record.__dict__)
        assert str(account) not in str(record.__dict__)
