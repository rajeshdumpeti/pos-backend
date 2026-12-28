"""Focus: rules, HTTP contract, the off switch and privacy."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.application.focus import FocusService
from app.config import load_settings
from app.domain.focus import (
    MAX_ROUNDS_A_DAY,
    FocusDay,
    FocusUnavailableError,
    FocusValidationError,
    clean_title,
)
from app.infrastructure.focus import SafeFocusDiagnostic
from app.main import create_app
from tests.planning_support import fixture as account_fixture
from tests.test_onboarding_api import Sessions

AUTH = {"Authorization": "Bearer valid-token", "X-Request-ID": "focus-test"}
PATH = "/api/v1/focus"
ZONE = "America/New_York"
TODAY = date(2027, 1, 18)
START = datetime(2027, 1, 18, 15, tzinfo=UTC)


class Store:
    def __init__(self):
        self.rows, self.plan_items, self.fail_commit = {}, set(), False


class Unit:
    """In-memory storage for tests; never selected by runtime composition."""

    def __init__(self, store):
        self.store, self.focus, self.committed = store, self, False

    def __enter__(self):
        self.before = deepcopy(self.store.rows)
        return self

    def __exit__(self, *_):
        if not self.committed:
            self.store.rows = self.before

    def commit(self):
        if self.store.fail_commit:
            raise FocusUnavailableError("Commit failed")
        self.committed = True

    def _of(self, account_id):
        return [
            row
            for row in sorted(
                self.store.rows.values(),
                key=lambda row: row.intent.ended_at,
                reverse=True,
            )
            if row.user_account_id == account_id
        ]

    def lock_account(self, account_id): ...

    def round(self, account_id, round_id):
        row = self.store.rows.get(round_id)
        return row if row and row.user_account_id == account_id else None

    def is_id_taken(self, round_id):
        return round_id in self.store.rows

    def owns_plan_item(self, account_id, item_id):
        return (account_id, item_id) in self.store.plan_items

    def count_on(self, account_id, day):
        return sum(row.intent.local_date == day for row in self._of(account_id))

    def save(self, value):
        self.store.rows[value.id] = value

    def delete(self, account_id, round_id):
        return (
            self.round(account_id, round_id) is not None
            and self.store.rows.pop(round_id) is not None
        )

    def days(self, account_id, start, end):
        found = {}
        for row in self._of(account_id):
            day = row.intent.local_date
            if start <= day <= end:
                old = found.get(day, FocusDay(day))
                found[day] = FocusDay(
                    day,
                    old.focused_seconds + row.intent.focused_seconds,
                    old.round_count + 1,
                )
        return list(found.values())

    def rounds_on(self, account_id, day, limit):
        return [r for r in self._of(account_id) if r.intent.local_date == day][:limit]

    def recent_titles(self, account_id, limit):
        titles = [
            row.intent.title
            for row in self._of(account_id)
            if row.intent.title and row.intent.plan_item_id is None
        ]
        return list(dict.fromkeys(titles))[:limit]


class Clock:
    def __init__(self):
        self.now = datetime(2027, 1, 18, 17, tzinfo=UTC)

    def __call__(self):
        return self.now


def make(enabled="true", *, complete=True, diagnostic=None):
    account, _, states, onboarding, _, plans = account_fixture()
    if not complete:
        states.clear()
    store, clock = Store(), Clock()
    client = TestClient(
        create_app(
            load_settings({"APP_ENV": "test", "FOCUS_ENABLED": enabled}),
            email_session_service=Sessions(account),
            onboarding_service=onboarding,
            plan_service=plans,
            focus_service=FocusService(
                lambda _: Unit(store), clock=clock, diagnostic=diagnostic
            ),
        ),
        raise_server_exceptions=False,
    )
    client.account = account
    return client, store, clock


def read(client):
    return client.get(PATH, headers=AUTH, params={"timezone": ZONE})


def body(minutes=25, start=START, **changes):
    return {
        "timezone": ZONE,
        "title": "Practice guitar",
        "local_date": str(TODAY),
        "started_at": start.isoformat(),
        "ended_at": (start + timedelta(minutes=minutes)).isoformat(),
        "focused_seconds": minutes * 60,
        "planned_minutes": minutes,
        **changes,
    }


def save(client, payload=None, round_id=None):
    return client.put(
        f"{PATH}/rounds/{round_id or uuid4()}", headers=AUTH, json=payload or body()
    )


def test_a_new_person_has_no_focus_time():
    answer = read(make()[0])
    assert answer.status_code == 200
    assert answer.json() == {
        "contract_version": "1.0",
        "local_date": "2027-01-18",
        "days": [
            {
                "local_date": f"2027-01-{day}",
                "focused_seconds": 0,
                "round_count": 0,
            }
            for day in range(12, 19)
        ],
        "rounds": [],
        "recent_titles": [],
    }


def test_a_round_is_stored_once_however_often_it_is_sent():
    client, store, _ = make()
    round_id = uuid4()
    first = save(client, round_id=round_id)
    assert first.status_code == 200
    assert save(client, round_id=round_id).json() == first.json() == read(client).json()
    assert len(store.rows) == 1
    assert first.json()["days"][-1] == {
        "local_date": "2027-01-18",
        "focused_seconds": 1500,
        "round_count": 1,
    }


def test_the_name_can_be_added_later_or_never():
    client, *_ = make()
    round_id = uuid4()
    nothing = save(client, body(title="   "), round_id).json()
    assert nothing["rounds"][0]["title"] is None
    assert nothing["recent_titles"] == []
    named = save(client, body(title="  Clean   my desk "), round_id).json()
    assert named["rounds"][0]["title"] == "Clean my desk"
    assert len(named["rounds"]) == 1


def test_own_words_come_back_and_names_of_tasks_do_not():
    client, store, _ = make()
    item = uuid4()
    store.plan_items.add((client.account, item))
    for index, title in enumerate(["A", "B", "A", "C", "D", "E", "F"]):
        save(client, body(1, START + timedelta(minutes=index), title=title))
    linked = save(
        client,
        body(
            1, START + timedelta(hours=1), title="Send report", plan_item_id=str(item)
        ),
    ).json()
    assert linked["rounds"][0]["plan_item_id"] == str(item)
    assert linked["recent_titles"] == ["F", "E", "D", "C", "A"]


def test_time_counts_even_when_its_task_is_gone_or_not_yours():
    client, store, _ = make()
    foreign = uuid4()
    store.plan_items.add((uuid4(), foreign))
    answer = save(client, body(plan_item_id=str(foreign)))
    assert answer.status_code == 200
    assert answer.json()["rounds"][0]["plan_item_id"] is None


def test_pauses_make_a_round_longer_but_never_the_focus():
    client, *_ = make()
    paused = body(ended_at=(START + timedelta(hours=2)).isoformat())
    assert save(client, paused).json()["days"][-1]["focused_seconds"] == 1500


@pytest.mark.parametrize(
    "change",
    [
        {"focused_seconds": 59},
        {"focused_seconds": 14_401},
        {"focused_seconds": 1_503},
        {"focused_seconds": "1500"},
        {"planned_minutes": 0},
        {"planned_minutes": 241},
        {"ended_at": START.isoformat()},
        {"ended_at": (START + timedelta(days=2)).isoformat()},
        {"started_at": "2027-01-18T10:00:00"},
        {"local_date": "2026-12-17"},
        {"local_date": "2027-01-20"},
        {"title": "x" * 201},
        {"title": 5},
        {"timezone": "Nowhere/City"},
        {"plan_item_id": "nope"},
        {"account_id": str(uuid4())},
    ],
)
def test_unclear_rounds_are_422_and_change_nothing(change):
    client, store, _ = make()
    answer = save(client, body(**change))
    assert (answer.status_code, answer.json()["code"]) == (
        422,
        "request_validation_failed",
    )
    assert store.rows == {}


def test_titles_are_one_clean_line():
    assert clean_title("a\n b\tc") == "a b c"
    assert clean_title("Cafe\u0301") == "Café"
    for bad in ("a\x00b", "a\x07"):
        with pytest.raises(FocusValidationError):
            clean_title(bad)


def test_days_follow_the_date_and_old_ones_leave_the_week():
    client, _, clock = make()
    save(client, body(10))
    save(client, body(5, START - timedelta(days=7), local_date="2027-01-11"))
    days = read(client).json()["days"]
    assert [day["focused_seconds"] for day in days] == [0, 0, 0, 0, 0, 0, 600]
    clock.now += timedelta(days=1)
    tomorrow = read(client).json()
    assert tomorrow["rounds"] == []
    assert tomorrow["days"][-2]["focused_seconds"] == 600


def test_a_day_has_a_limit_but_a_repeat_still_works():
    client, store, _ = make()
    ids = [uuid4() for _ in range(MAX_ROUNDS_A_DAY)]
    for round_id in ids:
        assert save(client, body(1), round_id).status_code == 200
    full = save(client, body(1))
    assert (full.status_code, full.json()["code"]) == (409, "focus_day_full")
    assert save(client, body(1), ids[0]).status_code == 200
    assert len(store.rows) == MAX_ROUNDS_A_DAY


def test_a_round_can_be_deleted_once():
    client, *_ = make()
    round_id = uuid4()
    save(client, round_id=round_id)

    def remove():
        return client.delete(
            f"{PATH}/rounds/{round_id}", headers=AUTH, params={"timezone": ZONE}
        )

    assert remove().json()["rounds"] == []
    again = remove()
    assert (again.status_code, again.json()["code"]) == (404, "focus_round_not_found")


def test_one_account_never_touches_another():
    client, store, _ = make()
    round_id = uuid4()
    save(client, round_id=round_id)
    stranger = uuid4()
    store.rows[round_id] = replace(store.rows[round_id], user_account_id=stranger)
    assert read(client).json()["rounds"] == []
    taken = save(client, round_id=round_id)
    assert (taken.status_code, taken.json()["code"]) == (409, "focus_round_conflict")
    assert (
        client.delete(
            f"{PATH}/rounds/{round_id}", headers=AUTH, params={"timezone": ZONE}
        ).status_code
        == 404
    )
    assert store.rows[round_id].user_account_id == stranger


def test_the_off_switch_is_off_by_default_and_hides_every_route():
    assert load_settings({"APP_ENV": "test"}).focus_enabled is False
    client, store, _ = make("false")
    assert {
        (r.status_code, r.json()["code"]) for r in (read(client), save(client))
    } == {(404, "focus_not_enabled")}
    assert store.rows == {}


def test_sign_in_and_onboarding_come_before_everything():
    for enabled in ("true", "false"):
        client, *_ = make(enabled)
        assert client.get(PATH, params={"timezone": ZONE}).status_code == 401
        client, *_ = make(enabled, complete=False)
        assert read(client).status_code == 403


def test_a_failed_save_is_a_safe_503():
    client, store, _ = make()
    store.fail_commit = True
    answer = save(client)
    assert (answer.status_code, answer.json()["code"]) == (
        503,
        "dependency_unavailable",
    )
    assert store.rows == {}


def test_logs_hold_codes_only(caplog):
    caplog.set_level("INFO", logger="pos.focus.persistence")
    client, *_ = make(diagnostic=SafeFocusDiagnostic())
    save(client, body(title="Private words"))
    (record,) = caplog.records
    assert (record.operation, record.outcome) == ("focus_round_save", "succeeded")
    logged = json.dumps(record.__dict__, default=str)
    assert "Private" not in logged and "1500" not in logged


def test_openapi_names_every_operation():
    schema = make()[0].get("/openapi.json").json()
    assert schema["paths"][PATH]["get"]["operationId"] == "get_focus"
    one = schema["paths"][PATH + "/rounds/{round_id}"]
    assert one["put"]["operationId"] == "save_focus_round"
    assert one["delete"]["operationId"] == "delete_focus_round"
    assert schema["x-pos-focus-contract-version"] == "1.0"
