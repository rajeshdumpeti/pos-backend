"""Water: rules, HTTP contract, the off switch and privacy."""

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.application.water import WaterService
from app.config import ConfigurationError, load_settings
from app.domain.water import WaterDay, WaterUnavailableError
from app.infrastructure.water import SafeWaterDiagnostic, _glasses, _mask
from app.main import create_app
from tests.planning_support import fixture as account_fixture
from tests.test_onboarding_api import Sessions

AUTH = {"Authorization": "Bearer valid-token", "X-Request-ID": "water-test"}
PATH = "/api/v1/water"
ZONE = "America/New_York"
TODAY = date(2027, 1, 18)


class Store:
    def __init__(self):
        self.rows = {}
        self.fail_commit = False


class Unit:
    """In-memory storage for tests; never selected by runtime composition."""

    def __init__(self, store):
        self.store, self.water, self.committed = store, self, False

    def __enter__(self):
        self.before = deepcopy(self.store.rows)
        return self

    def __exit__(self, *_):
        if not self.committed:
            self.store.rows = self.before

    def commit(self):
        if self.store.fail_commit:
            raise WaterUnavailableError("Commit failed")
        self.committed = True

    def days(self, account_id, start, end):
        return [
            WaterDay(day, glasses)
            for (owner, day), glasses in self.store.rows.items()
            if owner == account_id and start <= day <= end
        ]

    def has_days_before(self, account_id, day):
        return any(o == account_id and d < day for o, d in self.store.rows)

    def save(self, account_id, day, now):
        self.store.rows[account_id, day.local_date] = day.glasses

    def clear(self, account_id, day):
        self.store.rows.pop((account_id, day), None)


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
            load_settings({"APP_ENV": "test", "WATER_ENABLED": enabled}),
            email_session_service=Sessions(account),
            onboarding_service=onboarding,
            plan_service=plans,
            water_service=WaterService(
                lambda _: Unit(store), clock=clock, diagnostic=diagnostic
            ),
        ),
        raise_server_exceptions=False,
    )
    return client, store, clock


def read(client, zone=ZONE):
    return client.get(PATH, headers=AUTH, params={"timezone": zone})


def pour(client, *glasses, day=TODAY, zone=ZONE):
    return client.put(
        f"{PATH}/days/{day}",
        headers=AUTH,
        json={"timezone": zone, "filled_glasses": list(glasses)},
    )


def test_a_new_person_sees_eight_empty_glasses():
    client, *_ = make()
    response = read(client)
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "contract_version": "1.0",
        "local_date": "2027-01-18",
        "glass_count": 8,
        "filled_glasses": [],
        "days": [
            {"local_date": f"2027-01-{day}", "filled_count": 0} for day in range(12, 19)
        ],
        "has_history": False,
    }


def test_the_day_keeps_which_glasses_are_full_and_repeats_are_safe():
    client, *_ = make()
    first = pour(client, 5, 2)
    assert first.status_code == 200
    assert first.json()["filled_glasses"] == [2, 5]
    assert first.json()["days"][-1]["filled_count"] == 2
    assert pour(client, 5, 2).json() == first.json() == read(client).json()
    assert pour(client, 5).json()["filled_glasses"] == [5]


def test_emptying_the_last_glass_leaves_nothing_behind():
    client, store, _ = make()
    pour(client, 1)
    assert pour(client).json()["filled_glasses"] == []
    assert store.rows == {}


def test_a_new_day_starts_empty_and_history_begins():
    client, _, clock = make()
    pour(client, *range(1, 9))
    clock.now += timedelta(days=1)
    body = read(client).json()
    assert (body["local_date"], body["filled_glasses"]) == ("2027-01-19", [])
    assert [day["filled_count"] for day in body["days"]] == [0, 0, 0, 0, 0, 8, 0]
    assert body["has_history"] is True
    clock.now += timedelta(days=6)
    body = read(client).json()
    # Out of the 7 days, but the person still has a history.
    assert {day["filled_count"] for day in body["days"]} == {0}
    assert body["has_history"] is True


def test_only_today_can_change_and_the_timezone_decides_today():
    client, store, clock = make()
    for day in (TODAY - timedelta(days=1), TODAY + timedelta(days=1)):
        response = pour(client, 1, day=day)
        assert (response.status_code, response.json()["code"]) == (
            409,
            "water_day_closed",
        )
    assert store.rows == {}
    clock.now = datetime(2027, 1, 19, 3, tzinfo=UTC)  # Still the 18th in New York.
    assert pour(client, 1).status_code == 200
    kolkata = pour(client, 1, zone="Asia/Kolkata")
    assert kolkata.json()["code"] == "water_day_closed"
    assert read(client, "Asia/Kolkata").json()["local_date"] == "2027-01-19"


@pytest.mark.parametrize(
    "change",
    [
        {"filled_glasses": [0]},
        {"filled_glasses": [9]},
        {"filled_glasses": [1, 1]},
        {"filled_glasses": ["1"]},
        {"filled_glasses": [True]},
        {"filled_glasses": None},
        {"filled_glasses": list(range(1, 9)) + [1]},
        {"timezone": "Nowhere/City"},
        {"extra": True},
    ],
)
def test_invalid_bodies_are_422_and_change_nothing(change):
    client, store, _ = make()
    response = client.put(
        f"{PATH}/days/{TODAY}",
        headers=AUTH,
        json={"timezone": ZONE, "filled_glasses": [1], **change},
    )
    assert (response.status_code, response.json()["code"]) == (
        422,
        "request_validation_failed",
    )
    assert store.rows == {}


def test_one_account_never_sees_another():
    client, store, _ = make()
    store.rows[uuid4(), TODAY] = frozenset({1, 2, 3})
    store.rows[uuid4(), TODAY - timedelta(days=1)] = frozenset({1})
    body = read(client).json()
    assert (body["filled_glasses"], body["has_history"]) == ([], False)


def test_the_off_switch_is_off_by_default_and_hides_every_route():
    assert load_settings({"APP_ENV": "test"}).water_enabled is False
    with pytest.raises(ConfigurationError):
        load_settings({"APP_ENV": "test", "WATER_ENABLED": "maybe"})
    client, store, _ = make("false")
    assert {
        (r.status_code, r.json()["code"]) for r in (read(client), pour(client, 1))
    } == {(404, "water_not_enabled")}
    assert store.rows == {}


def test_sign_in_and_onboarding_come_before_everything():
    for enabled in ("true", "false"):
        client, *_ = make(enabled)
        assert client.get(PATH, params={"timezone": ZONE}).status_code == 401
        client, *_ = make(enabled, complete=False)
        assert read(client).status_code == 403


def test_a_failed_save_is_a_safe_503_and_keeps_the_old_day():
    client, store, _ = make()
    pour(client, 1)
    store.fail_commit = True
    response = pour(client, 1, 2)
    assert (response.status_code, response.json()["code"]) == (
        503,
        "dependency_unavailable",
    )
    assert read(client).json()["filled_glasses"] == [1]


def test_logs_hold_codes_only(caplog):
    caplog.set_level("INFO", logger="pos.water.persistence")
    client, *_ = make(diagnostic=SafeWaterDiagnostic())
    pour(client, 1, 2, 3)
    (record,) = caplog.records
    assert (record.operation, record.outcome) == ("water_day_set", "succeeded")
    assert "2027-01-18" not in json.dumps(record.__dict__, default=str)


def test_stored_glasses_round_trip():
    for mask in range(256):
        assert _mask(_glasses(mask)) == mask


def test_openapi_names_both_operations():
    schema = make()[0].get("/openapi.json").json()
    assert schema["paths"][PATH]["get"]["operationId"] == "get_water"
    day = schema["paths"][PATH + "/days/{local_date}"]
    assert day["put"]["operationId"] == "set_water_day"
    assert schema["x-pos-water-contract-version"] == "1.0"


def test_a_past_day_changes_only_when_it_is_corrected_on_purpose():
    client, *_ = make()

    def correct(day):
        return client.put(
            f"{PATH}/days/{day}",
            headers=AUTH,
            json={"timezone": ZONE, "filled_glasses": [1, 2], "is_correction": True},
        )

    yesterday = TODAY - timedelta(days=1)
    assert pour(client, 1, day=yesterday).status_code == 409
    assert correct(yesterday).json()["days"][-2]["filled_count"] == 2
    for bad in (TODAY + timedelta(days=1), TODAY - timedelta(days=32)):
        assert correct(bad).status_code == 409
