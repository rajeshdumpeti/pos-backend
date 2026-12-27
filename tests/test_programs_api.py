"""Programs HTTP contract, the off switch and privacy."""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigurationError, load_settings
from app.infrastructure.programs import SafeProgramDiagnostic
from app.main import create_app
from tests.planning_support import fixture as account_fixture
from tests.programs_support import START, ZONE, Clock, Store, Unit
from app.application.programs import ProgramService
from tests.test_onboarding_api import Sessions

AUTH = {"Authorization": "Bearer valid-token", "X-Request-ID": "programs-test"}
CREATE = {**AUTH, "Idempotency-Key": "programs-create"}
PATH = "/api/v1/programs"
HABITS = [
    {
        "name": "Walk",
        "kind": "walk",
        "target_kind": "amount",
        "unit": "min",
        "targets": [{"from_week": 1, "amount": 20}, {"from_week": 2, "amount": 30}],
        "points": 6,
        "weekdays": [1, 2, 3, 4, 5, 6, 7],
        "reminder_time": "07:35",
    },
    {
        "name": "Sleep on time",
        "kind": "sleep",
        "target_kind": "time",
        "targets": [{"from_week": 1, "time": "23:00"}],
        "points": 4,
        "weekdays": [1, 2, 3, 4, 5],
    },
]
BODY = {
    "timezone": ZONE,
    "name": "Reset",
    "template_code": "blank",
    "start_date": START.isoformat(),
    "length_weeks": 2,
    "check_in_time": "21:30",
    "habits": HABITS,
}


def make(enabled="true", *, complete=True, diagnostic=None):
    account, _, states, onboarding, _, plans = account_fixture()
    if not complete:
        states.clear()
    store, clock = Store(), Clock()
    client = TestClient(
        create_app(
            load_settings({"APP_ENV": "test", "PROGRAMS_ENABLED": enabled}),
            email_session_service=Sessions(account),
            onboarding_service=onboarding,
            plan_service=plans,
            program_service=ProgramService(
                lambda _: Unit(store), clock=clock, diagnostic=diagnostic
            ),
        ),
        raise_server_exceptions=False,
    )
    return client, store, clock


def overview(client):
    return client.get(PATH, headers=AUTH, params={"timezone": ZONE})


def test_the_whole_flow():
    client, _, clock = make()
    empty = overview(client)
    assert empty.status_code == 200
    assert empty.json() == {
        "contract_version": "1.0",
        "local_date": "2027-01-02",
        "current": None,
        "past": [],
    }
    created = client.post(PATH, headers=CREATE, json=BODY)
    assert created.status_code == 201
    program = created.json()
    assert "user_account_id" not in created.text
    assert client.post(PATH, headers=CREATE, json=BODY).json() == program
    assert (program["status"], program["end_date"]) == ("active", "2027-01-15")
    assert (program["day_number"], program["day_count"]) == (1, 14)
    assert program["habits"][0]["targets"][1] == {
        "from_week": 2,
        "amount": 30,
        "time": None,
    }
    path = f"{PATH}/{program['id']}"
    walk, sleep = (habit["id"] for habit in program["habits"])

    # Saturday: sleep is a rest day here, worth its 4 points.
    logged = client.patch(
        f"{path}/days/2027-01-02",
        headers=AUTH,
        json={
            "timezone": ZONE,
            "marks": [{"habit_id": walk, "is_done": True}],
            "food_note": "Eggs",
            "mood": "good",
            "is_check_in": True,
        },
    )
    assert logged.status_code == 200
    day = logged.json()["loggable_days"][-1]
    assert (day["score"], day["done_count"], day["habit_count"]) == (10, 2, 2)
    assert (day["is_today"], day["is_logged"], day["mood"]) == (True, True, "good")
    # Leaving the note out keeps it; null clears it.
    keep = client.patch(
        f"{path}/days/2027-01-02",
        headers=AUTH,
        json={"timezone": ZONE, "mood": None},
    ).json()["loggable_days"][-1]
    assert (keep["food_note"], keep["mood"]) == ("Eggs", None)

    week = client.get(f"{path}/weeks/1", headers=AUTH, params={"timezone": ZONE})
    assert week.json()["days"][0] == {
        "local_date": "2027-01-02",
        "state": "logged",
        "score": 10,
    }
    assert (
        client.get(
            f"{path}/weeks/3", headers=AUTH, params={"timezone": ZONE}
        ).status_code
        == 404
    )

    edited = client.put(
        path,
        headers=AUTH,
        json={
            "timezone": ZONE,
            "expected_version": 1,
            "name": "Reset 2",
            "check_in_time": None,
            "habits": [
                {**HABITS[0], "id": walk, "points": 10},
            ],
        },
    )
    assert edited.status_code == 200
    assert (edited.json()["version"], len(edited.json()["habits"])) == (2, 1)
    stale = client.post(
        f"{path}/pause", headers=AUTH, json={"timezone": ZONE, "expected_version": 1}
    )
    assert (stale.status_code, stale.json()["code"]) == (
        409,
        "program_version_conflict",
    )
    version = 2
    for name, status in (("pause", "paused"), ("resume", "active"), ("end", "ended")):
        result = client.post(
            f"{path}/{name}",
            headers=AUTH,
            json={"timezone": ZONE, "expected_version": version},
        )
        assert (result.status_code, result.json()["status"]) == (200, status)
        version = result.json()["version"]
    assert overview(client).json()["past"][0]["status"] == "ended"
    assert client.delete(path, headers=AUTH).status_code == 204
    gone = client.get(path, headers=AUTH, params={"timezone": ZONE})
    assert (gone.status_code, gone.json()["code"]) == (404, "program_not_found")


def test_the_off_switch_is_off_by_default_and_hides_every_route():
    assert load_settings({"APP_ENV": "test"}).programs_enabled is False
    with pytest.raises(ConfigurationError):
        load_settings({"APP_ENV": "test", "PROGRAMS_ENABLED": "maybe"})
    client, store, _ = make("false")
    answers = [
        overview(client),
        client.post(PATH, headers=CREATE, json=BODY),
        client.delete(f"{PATH}/{uuid4()}", headers=AUTH),
    ]
    assert {(r.status_code, r.json()["code"]) for r in answers} == {
        (404, "programs_not_enabled")
    }
    assert store.programs == {}


def test_authentication_and_onboarding_come_before_everything():
    for enabled in ("true", "false"):
        client, *_ = make(enabled)
        missing = client.get(PATH, params={"timezone": ZONE})
        assert (missing.status_code, missing.headers["cache-control"]) == (
            401,
            "no-store",
        )
    client, *_ = make(complete=False)
    assert overview(client).json()["code"] == "onboarding_required"


@pytest.mark.parametrize(
    "change",
    [
        {"start_date": "02/01/2027"},
        {"start_date": 1798848000},
        {"length_weeks": "2"},
        {"length_weeks": 27},
        {"check_in_time": "9:30"},
        {"check_in_time": "24:00"},
        {"template_code": "other"},
        {"habits": []},
        {"habits": [HABITS[0]]},
        {"habits": [{**HABITS[0], "points": 10, "weekdays": [8]}]},
        {"extra": True},
        {"timezone": "Nowhere/City"},
    ],
)
def test_invalid_bodies_are_422_and_never_echo_the_input(change):
    client, store, _ = make()
    response = client.post(
        PATH, headers=CREATE, json={**BODY, "name": "private-name", **change}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "request_validation_failed"
    assert "private-name" not in response.text
    assert store.programs == {}


def test_state_conflicts_have_their_own_codes():
    client, *_ = make()
    program = client.post(PATH, headers=CREATE, json=BODY).json()
    second = client.post(
        PATH, headers={**CREATE, "Idempotency-Key": "another"}, json=BODY
    )
    assert second.json()["code"] == "program_already_active"
    changed = client.post(PATH, headers=CREATE, json={**BODY, "name": "Changed"})
    assert changed.json()["code"] == "program_idempotency_conflict"
    future = client.patch(
        f"{PATH}/{program['id']}/days/2027-01-09",
        headers=AUTH,
        json={"timezone": ZONE, "mood": "good"},
    )
    assert (future.status_code, future.json()["code"]) == (
        409,
        "program_state_conflict",
    )


def test_logs_hold_codes_only(caplog):
    caplog.set_level("INFO", logger="pos.programs.persistence")
    client, *_ = make(diagnostic=SafeProgramDiagnostic())
    body = {**BODY, "name": "private-name"}
    program = client.post(PATH, headers=CREATE, json=body).json()
    client.patch(
        f"{PATH}/{program['id']}/days/2027-01-02",
        headers=AUTH,
        json={"timezone": ZONE, "food_note": "private-note", "mood": "low"},
    )
    assert [record.operation for record in caplog.records] == [
        "program_create",
        "program_day_log",
    ]
    written = json.dumps([record.__dict__ for record in caplog.records], default=str)
    for secret in ("private-name", "private-note", 'low"', program["id"]):
        assert secret not in written


def test_unavailable_storage_is_a_safe_503():
    client, store, _ = make()
    store.fail_commit = True
    response = client.post(PATH, headers=CREATE, json=BODY)
    assert (response.status_code, response.json()["code"]) == (
        503,
        "dependency_unavailable",
    )


def test_openapi_names_every_operation():
    client, *_ = make()
    schema = client.get("/openapi.json").json()
    operations = {
        operation["operationId"]
        for path, item in schema["paths"].items()
        if path.startswith(PATH)
        for operation in item.values()
    }
    assert operations == {
        "get_programs_overview",
        "create_program",
        "get_program",
        "edit_program",
        "delete_program",
        "pause_program",
        "resume_program",
        "end_program",
        "log_program_day",
        "get_program_week",
    }
    assert schema["x-pos-programs-contract-version"] == "1.0"
