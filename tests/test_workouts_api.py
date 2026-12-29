"""Workout HTTP contract, the off switch and privacy."""

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.application.workouts import WorkoutService
from app.config import ConfigurationError, load_settings
from app.infrastructure.workouts import SafeWorkoutDiagnostic
from app.main import create_app
from tests.planning_support import fixture as account_fixture
from tests.test_onboarding_api import Sessions
from tests.workouts_support import ZONE, Clock, Store, Unit

AUTH = {"Authorization": "Bearer valid-token", "X-Request-ID": "workout-test"}
PATH = "/api/v1/workout"
BENCH = {
    "exercise_key": "bench_press",
    "exercise_name": "Bench press",
    "measure": "load_reps",
    "area": "chest",
}
PLAN = {
    "timezone": ZONE,
    "source": "coach",
    "goal": "build_muscle",
    "experience": "some",
    "weight_unit": "kg",
    "weekdays": [1, 3, 5],
    "sessions": [
        {
            "name": "Upper body",
            "exercises": [
                {
                    **BENCH,
                    "set_count": 3,
                    "target_amount": 12,
                    "start_load_grams": 40_000,
                }
            ],
        }
    ],
}
ENTRY = {
    **BENCH,
    "planned_set_count": 3,
    "target_amount": 12,
    "target_load_grams": 40_000,
    "goal_amount": 12,
    "sets": [
        {"amount": 12, "load_grams": 40_000},
        {"amount": 10, "load_grams": 40_000},
        {"amount": None},
    ],
}
WORKOUT = {
    "timezone": ZONE,
    "name": "Upper body",
    "local_date": "2027-01-18",
    "started_at": "2027-01-18T17:00:00-05:00",
    "finished_at": "2027-01-18T17:35:00-05:00",
    "entries": [ENTRY],
}


def make(enabled="true", *, complete=True, diagnostic=None):
    account, _, states, onboarding, _, plans = account_fixture()
    if not complete:
        states.clear()
    store, clock = Store(), Clock()
    client = TestClient(
        create_app(
            load_settings({"APP_ENV": "test", "WORKOUT_ENABLED": enabled}),
            email_session_service=Sessions(account),
            onboarding_service=onboarding,
            plan_service=plans,
            workout_service=WorkoutService(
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
    assert overview(client).json() == {
        "contract_version": "1.0",
        "local_date": "2027-01-18",
        "plan": None,
        "recent_workouts": [],
        "has_more_workouts": False,
        "day_choices": [],
        "rest_notes": [],
        "next_targets": [],
        "day_setups": [],
    }

    created = client.put(f"{PATH}/plan", headers=AUTH, json=PLAN)
    assert created.status_code == 200
    assert "user_account_id" not in created.text
    plan = created.json()["plan"]
    assert plan["schedules"] == [{"from_date": "2027-01-18", "weekdays": [1, 3, 5]}]
    assert plan["sessions"][0]["exercises"] == PLAN["sessions"][0]["exercises"]
    session_id = plan["sessions"][0]["id"]

    workout_id = str(uuid4())
    path = f"{PATH}/workouts/{workout_id}"
    body = {**WORKOUT, "plan_session_id": session_id, "takes_plan_turn": True}
    saved = client.put(path, headers=AUTH, json=body)
    assert saved.status_code == 200
    workout = saved.json()
    assert workout["id"] == workout_id
    assert workout["started_at"] == "2027-01-18T22:00:00Z"
    assert workout["entries"][0]["sets"][2] == {
        "amount": None,
        "load_grams": None,
        "distance_meters": None,
    }
    assert (workout["takes_plan_turn"], workout["plan_session_position"]) == (True, 0)
    assert client.put(path, headers=AUTH, json=body).json() == workout
    assert client.get(path, headers=AUTH).json() == workout
    assert overview(client).json()["recent_workouts"] == [workout]

    page = client.get(f"{PATH}/workouts", headers=AUTH, params={"limit": 1}).json()
    assert page == {"items": [workout], "next_cursor": None, "has_more": False}

    stale = client.put(path, headers=AUTH, json={**body, "name": "Push"})
    assert (stale.status_code, stale.json()["code"]) == (
        409,
        "workout_version_conflict",
    )
    fixed = client.put(
        path, headers=AUTH, json={**body, "name": "Push", "expected_version": 1}
    )
    assert (fixed.json()["name"], fixed.json()["version"]) == ("Push", 2)

    days = client.patch(
        f"{PATH}/days",
        headers=AUTH,
        json={
            "timezone": ZONE,
            "changes": [
                {"local_date": "2027-01-20", "choice": "moved"},
                {"local_date": "2027-01-21", "choice": "added"},
            ],
        },
    ).json()["day_choices"]
    assert [(d["local_date"], d["choice"]) for d in days] == [
        ("2027-01-20", "moved"),
        ("2027-01-21", "added"),
    ]

    clock.forward()
    rest = client.put(
        f"{PATH}/days/2027-01-19/rest-note",
        headers=AUTH,
        json={"timezone": ZONE, "feeling": "very_sore", "note": "Chest"},
    ).json()
    assert rest["rest_notes"] == [
        {"local_date": "2027-01-19", "feeling": "very_sore", "note": "Chest"}
    ]

    target = client.put(
        f"{PATH}/next-targets/bench_press",
        headers=AUTH,
        json={"timezone": ZONE, "target_amount": 10, "load_grams": 42_500},
    ).json()["next_targets"][0]
    assert (target["exercise_key"], target["load_grams"]) == ("bench_press", 42_500)
    assert (
        client.delete(
            f"{PATH}/next-targets/bench_press",
            headers=AUTH,
            params={"timezone": ZONE},
        ).json()["next_targets"]
        == []
    )

    gone = client.delete(
        f"{PATH}/plan", headers=AUTH, params={"timezone": ZONE, "expected_version": 1}
    )
    assert gone.json()["plan"] is None
    assert len(gone.json()["recent_workouts"]) == 1
    removed = client.delete(path, headers=AUTH)
    assert (removed.status_code, removed.content) == (204, b"")
    missing = client.get(path, headers=AUTH)
    assert (missing.status_code, missing.json()["code"]) == (404, "workout_not_found")
    assert missing.headers["cache-control"] == "no-store"


def test_the_off_switch_is_off_by_default_and_hides_every_route():
    assert load_settings({"APP_ENV": "test"}).workout_enabled is False
    with pytest.raises(ConfigurationError):
        load_settings({"APP_ENV": "test", "WORKOUT_ENABLED": "maybe"})
    client, store, _ = make("false")
    answers = [
        overview(client),
        client.put(f"{PATH}/plan", headers=AUTH, json=PLAN),
        client.put(f"{PATH}/workouts/{uuid4()}", headers=AUTH, json=WORKOUT),
        client.get(f"{PATH}/workouts", headers=AUTH),
        client.delete(f"{PATH}/workouts/{uuid4()}", headers=AUTH),
    ]
    assert {(r.status_code, r.json()["code"]) for r in answers} == {
        (404, "workout_not_enabled")
    }
    assert (store.plans, store.workouts) == ({}, {})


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
        {"weekdays": []},
        {"weekdays": ["1"]},
        {"weekdays": [8]},
        {"weight_unit": "stone"},
        {"source": "friend"},
        {"sessions": []},
        {"timezone": "Mars/Base"},
        {"unknown": 1},
        {"start_over": "yes"},
    ],
)
def test_wrong_plans_are_named_and_refused(change):
    client, store, _ = make()
    response = client.put(f"{PATH}/plan", headers=AUTH, json={**PLAN, **change})
    assert (response.status_code, response.json()["code"]) == (
        422,
        "request_validation_failed",
    )
    assert store.plans == {}


@pytest.mark.parametrize(
    "change",
    [
        {"local_date": 1799000000},
        {"local_date": "18/01/2027"},
        {"started_at": "2027-01-18T17:00:00"},
        {"started_at": 1799000000},
        {"entries": []},
        {"entries": [{**ENTRY, "sets": [{"amount": 12.5}]}]},
        {"entries": [{**ENTRY, "sets": [{"amount": "12"}]}]},
        {"entries": [{**ENTRY, "sets": [{"amount": 0}]}]},
        {"entries": [{**ENTRY, "sets": [{"load_grams": 40_000}]}]},
        {"entries": [{**ENTRY, "sets": [{"amount": 1, "load_grams": -1}]}]},
        {"entries": [{**ENTRY, "exercise_key": "DROP TABLE"}]},
        {"entries": [{**ENTRY, "measure": "miles"}]},
        {"takes_plan_turn": True},
        {"note": "x" * 301},
    ],
)
def test_wrong_workouts_are_refused(change):
    client, store, _ = make()
    response = client.put(
        f"{PATH}/workouts/{uuid4()}", headers=AUTH, json={**WORKOUT, **change}
    )
    assert (response.status_code, response.json()["code"]) == (
        422,
        "request_validation_failed",
    )
    assert store.workouts == {}


def test_a_day_can_be_prepared():
    client, _, clock = make()
    path = f"{PATH}/days/2027-01-18/setup"
    curl = {
        "exercise_key": "biceps_curl",
        "exercise_name": "Biceps curl",
        "measure": "load_reps",
        "area": "arms",
        "change": "added",
        "set_count": 3,
        "target_amount": 8,
        "load_grams": 20_000,
        "set_amounts": [12, 10, 8],
    }
    body = {"timezone": ZONE, "start_time": "18:00", "exercises": [curl]}
    without_plan = client.put(path, headers=AUTH, json=body)
    assert (without_plan.status_code, without_plan.json()["code"]) == (
        404,
        "workout_plan_not_found",
    )
    plan = client.put(f"{PATH}/plan", headers=AUTH, json=PLAN).json()["plan"]
    session_id = plan["sessions"][0]["id"]
    body["plan_session_id"] = session_id
    saved = client.put(path, headers=AUTH, json=body)
    assert saved.status_code == 200
    assert saved.json()["plan"] == plan
    (setup,) = saved.json()["day_setups"]
    assert setup.pop("set_at") == "2027-01-18T17:00:00Z"
    assert setup == {
        "local_date": "2027-01-18",
        "plan_session_id": session_id,
        "start_time": "18:00",
        "exercises": [curl],
    }
    assert client.put(path, headers=AUTH, json=body).json() == saved.json()
    gone = client.put(path, headers=AUTH, json={"timezone": ZONE})
    assert gone.json()["day_setups"] == []
    changed = client.put(
        path, headers=AUTH, json={**body, "plan_session_id": str(uuid4())}
    )
    assert (changed.status_code, changed.json()["code"]) == (
        409,
        "workout_version_conflict",
    )
    for bad in (
        {"start_time": "6 PM"},
        {"start_time": "24:00"},
        {"exercises": [curl, curl]},
        {"exercises": [{**curl, "set_count": 11}]},
        {"exercises": [{**curl, "set_count": 2}]},
        {"exercises": [{**curl, "measure": "reps"}]},
        {"exercises": [{**curl, "change": "done"}]},
        {"note": "x"},
    ):
        assert client.put(path, headers=AUTH, json={**body, **bad}).status_code == 422
    for day in ("2027-01-17", "2027-01-26"):
        far = client.put(f"{PATH}/days/{day}/setup", headers=AUTH, json=body)
        assert far.status_code == 422


def test_logs_hold_codes_only(caplog):
    caplog.set_level("INFO", logger="pos.workouts.persistence")
    client, *_ = make(diagnostic=SafeWorkoutDiagnostic())
    workout_id = str(uuid4())
    client.put(
        f"{PATH}/workouts/{workout_id}",
        headers=AUTH,
        json={**WORKOUT, "name": "private-name", "note": "private-note"},
    )
    client.put(
        f"{PATH}/days/2027-01-18/rest-note",
        headers=AUTH,
        json={"timezone": ZONE, "feeling": "very_sore", "note": "private-body"},
    )
    client.put(f"{PATH}/plan", headers=AUTH, json=PLAN)
    caplog.records.pop()
    client.put(
        f"{PATH}/days/2027-01-18/setup",
        headers=AUTH,
        json={
            "timezone": ZONE,
            "start_time": "18:00",
            "exercises": [
                {
                    **BENCH,
                    "exercise_name": "private-curl",
                    "change": "added",
                    "set_count": 3,
                    "target_amount": 10,
                    "load_grams": 40_000,
                }
            ],
        },
    )
    assert [record.operation for record in caplog.records] == [
        "workout_save",
        "workout_rest_note_save",
        "workout_day_setup_save",
    ]
    written = json.dumps([record.__dict__ for record in caplog.records], default=str)
    for secret in (
        "private-name",
        "private-note",
        "private-body",
        "private-curl",
        "18:00",
        "very_sore",
        "bench",
        "40000",
        workout_id,
    ):
        assert secret not in written


def test_refused_values_are_never_echoed():
    client, *_ = make()
    response = client.put(
        f"{PATH}/workouts/{uuid4()}",
        headers=AUTH,
        json={**WORKOUT, "note": "private-" + "x" * 300},
    )
    assert response.status_code == 422
    assert "private-" not in response.text


def test_unavailable_storage_is_a_safe_503():
    client, store, _ = make()
    store.fail_commit = True
    response = client.put(f"{PATH}/workouts/{uuid4()}", headers=AUTH, json=WORKOUT)
    assert (response.status_code, response.json()["code"]) == (
        503,
        "dependency_unavailable",
    )


def test_openapi_names_every_operation():
    client, *_ = make()
    schema = client.app.openapi()
    names = {
        operation["operationId"]
        for path, methods in schema["paths"].items()
        if path.startswith(PATH)
        for operation in methods.values()
    }
    assert names == {
        "get_workout_overview",
        "save_workout_plan",
        "delete_workout_plan",
        "list_workouts",
        "get_workout",
        "save_workout",
        "delete_workout",
        "change_workout_days",
        "save_workout_rest_note",
        "save_workout_day_setup",
        "save_workout_next_target",
        "delete_workout_next_target",
    }
    assert schema["x-pos-workout-contract-version"] == "1.0"
