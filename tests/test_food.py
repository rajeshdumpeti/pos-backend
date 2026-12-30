"""Food: rules, HTTP contract, the off switch and privacy."""

from collections import Counter
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
import json
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.application.food import FoodService
from app.config import ConfigurationError, load_settings
from app.domain.food import FoodUnavailableError
from app.infrastructure.food import SafeFoodDiagnostic
from app.main import create_app
from tests.planning_support import fixture as account_fixture
from tests.test_onboarding_api import Sessions

AUTH = {"Authorization": "Bearer valid-token", "X-Request-ID": "food-test"}
PATH = "/api/v1/food"
ZONE = "America/New_York"
TODAY = date(2027, 1, 18)
GOALS = {
    "calorie_goal": 2000,
    "protein_goal_grams": 110,
    "fiber_goal_grams": 28,
    "are_calories_hidden": False,
    "avoided": ["pork"],
    "favorites": ["usda:171287"],
}
EGG = {
    "food_reference": "usda:171287",
    "name": "Egg",
    "picture": "egg",
    "unit_name": "egg",
    "unit_name_many": "eggs",
    "unit_milligrams": 50_000,
    "nutrients": {
        "energy_calories": 72_000,
        "protein_milligrams": 6_300,
        "carbs_milligrams": 400,
        "fat_milligrams": 4_800,
        "fiber_milligrams": 0,
    },
    "numbers_from": "list",
    "quantity_milli": 2000,
    "is_in_grams": False,
}


class Store:
    def __init__(self):
        self.settings, self.entries, self.own, self.meals = {}, {}, {}, {}
        self.fail_commit = False
        self.products, self.asked = [], []


class Unit:
    """In-memory storage for tests; never selected by runtime composition."""

    PARTS = ("settings", "entries", "own", "meals")

    def __init__(self, store):
        self.store, self.food, self.committed = store, Repository(store), False

    def __enter__(self):
        self.before = {part: deepcopy(getattr(self.store, part)) for part in self.PARTS}
        return self

    def __exit__(self, *_):
        if not self.committed:
            for part, value in self.before.items():
                setattr(self.store, part, value)

    def commit(self):
        if self.store.fail_commit:
            raise FoodUnavailableError("Commit failed")
        self.committed = True


class Repository:
    def __init__(self, store):
        self.store = store

    def lock_account(self, account):
        pass

    def products(self, words):
        self.store.asked.append(words)
        return self.store.products

    def settings(self, account):
        return self.store.settings.get(account)

    def save_settings(self, account, settings, now):
        self.store.settings[account] = settings

    def _mine(self, table, account):
        return [value for owner, value in table.values() if owner == account]

    def entries(self, account, start, end):
        return sorted(
            (
                one
                for one in self._mine(self.store.entries, account)
                if start <= one.local_date <= end
            ),
            key=lambda one: (one.local_date, one.eaten_minute),
        )

    def entries_by_id(self, account, ids):
        ids = set(ids)
        return [one for one in self._mine(self.store.entries, account) if one.id in ids]

    def taken_entry_ids(self, account, ids):
        return frozenset(
            one for one in ids if self.store.entries.get(one, (account,))[0] != account
        )

    def counts(self, account, days):
        return Counter(
            one.local_date for one in self._mine(self.store.entries, account)
        )

    def save_entries(self, account, entries, now):
        for entry in entries:
            self.store.entries[entry.id] = (account, entry)

    def _drop(self, table, account, key):
        if table.get(key, (None,))[0] == account:
            del table[key]

    def delete_entry(self, account, key):
        self._drop(self.store.entries, account, key)

    def delete_all(self, account):
        self.store.settings.pop(account, None)
        for table in (self.store.entries, self.store.own, self.store.meals):
            for key in [key for key, (owner, _) in table.items() if owner == account]:
                del table[key]

    def _put(self, table, account, value):
        if table.get(value.id, (account,))[0] != account:
            return False
        table[value.id] = (account, value)
        return True

    def own_foods(self, account):
        return self._mine(self.store.own, account)

    def save_own_food(self, account, food, now):
        return self._put(self.store.own, account, food)

    def delete_own_food(self, account, key):
        self._drop(self.store.own, account, key)

    def saved_meals(self, account):
        return self._mine(self.store.meals, account)

    def save_meal(self, account, meal, now):
        return self._put(self.store.meals, account, meal)

    def delete_meal(self, account, key):
        self._drop(self.store.meals, account, key)


class Clock:
    now = datetime(2027, 1, 18, 17, tzinfo=UTC)

    def __call__(self):
        return self.now


def make(enabled="true", *, complete=True, diagnostic=None, goals=True):
    account, _, states, onboarding, _, plans = account_fixture()
    if not complete:
        states.clear()
    store = Store()
    client = TestClient(
        create_app(
            load_settings({"APP_ENV": "test", "FOOD_ENABLED": enabled}),
            email_session_service=Sessions(account),
            onboarding_service=onboarding,
            plan_service=plans,
            food_service=FoodService(
                lambda _: Unit(store), clock=Clock(), diagnostic=diagnostic
            ),
        ),
        raise_server_exceptions=False,
    )
    client.headers.update(AUTH)
    if goals and enabled == "true" and complete:
        assert client.put(PATH + "/settings", json=GOALS).status_code == 200
    return client, store


def change(**values):
    portion = {**EGG, **values.pop("portion", {})}
    return {
        "id": str(uuid4()),
        "local_date": str(TODAY),
        "meal": "breakfast",
        "eaten_minute": 490,
        "portion": portion,
        "source": "search",
        "note": None,
        "is_new": True,
        **values,
    }


def save(client, *entries, zone=ZONE):
    return client.put(
        PATH + "/entries", json={"timezone": zone, "entries": list(entries)}
    )


def read(client, zone=ZONE):
    return client.get(PATH, params={"timezone": zone})


def refused(response):
    return response.status_code, response.json()["code"]


INVALID = (422, "request_validation_failed")


def test_a_new_person_has_no_goals_and_cannot_log_before_setting_them():
    client, store = make(goals=False)
    assert read(client).json() == {
        "contract_version": "1.0",
        "local_date": "2027-01-18",
        "settings": None,
        "entries": [],
        "own_foods": [],
        "saved_meals": [],
    }
    assert refused(save(client, change())) == (409, "food_goals_missing")
    assert store.entries == {}
    assert client.put(PATH + "/settings", json=GOALS).json() == GOALS
    assert save(client, change()).status_code == 200


@pytest.mark.parametrize(
    "values",
    [
        {"calorie_goal": 1199},
        {"calorie_goal": 6001},
        {"calorie_goal": "2000"},
        {"protein_goal_grams": 19},
        {"protein_goal_grams": 301},
        {"fiber_goal_grams": 4},
        {"fiber_goal_grams": 81},
        {"calorie_goal": None},
        {"avoided": ["cake"]},
        {"avoided": ["pork", "pork"]},
        {"favorites": ["usda:1", "usda:1"]},
        {"favorites": ["https://example.com"]},
        {"carbs_goal_grams": 200},
    ],
)
def test_goals_outside_the_safe_range_are_refused(values):
    client, store = make()
    before = dict(store.settings)
    response = client.put(PATH + "/settings", json={**GOALS, **values})
    assert refused(response) == INVALID
    assert store.settings == before


def test_a_meal_is_saved_together_and_sending_it_again_changes_nothing():
    client, store = make()
    egg, toast = change(), change(portion={"name": "Toast", "food_reference": None})
    first = save(client, egg, toast)
    assert first.status_code == 200
    assert [one["portion"]["name"] for one in first.json()["entries"]] == [
        "Egg",
        "Toast",
    ]
    assert save(client, egg, toast).json() == first.json()
    assert read(client).json()["entries"] == first.json()["entries"]
    assert len(store.entries) == 2
    bad = save(client, change(), change(eaten_minute=1440))
    assert refused(bad) == INVALID
    assert len(store.entries) == 2


def test_food_can_be_changed_moved_and_deleted_and_never_comes_back():
    client, _ = make()
    egg = change()
    save(client, egg)
    moved = {
        **egg,
        "meal": "dinner",
        "local_date": str(TODAY - timedelta(days=1)),
        "portion": {**egg["portion"], "quantity_milli": 1500},
        "note": "  ate   out ",
        "is_new": False,
    }
    saved = save(client, moved).json()["entries"][0]
    assert (saved["meal"], saved["note"]) == ("dinner", "ate out")
    assert saved["portion"]["quantity_milli"] == 1500
    for _ in range(2):
        assert client.delete(f"{PATH}/entries/{egg['id']}").status_code == 204
    assert refused(save(client, moved)) == (404, "food_entry_not_found")
    assert read(client).json()["entries"] == []


def test_unknown_numbers_stay_unknown_and_zero_stays_zero():
    client, _ = make()
    numbers = {**dict.fromkeys(EGG["nutrients"]), "carbs_milligrams": 0}
    save(client, change(portion={"nutrients": numbers, "numbers_from": "own"}))
    (entry,) = read(client).json()["entries"]
    assert entry["portion"]["nutrients"] == numbers


@pytest.mark.parametrize(
    "values",
    [
        {"meal": "brunch"},
        {"eaten_minute": -1},
        {"source": "photo"},
        {"note": "x" * 121},
        {"note": "a\u0000b"},
        {"local_date": "2026-12-17"},
        {"local_date": "2027-01-20"},
        {"portion": {"name": "   "}},
        {"portion": {"name": "x" * 81}},
        {"portion": {"quantity_milli": 0}},
        {"portion": {"quantity_milli": 1_000_001}},
        {"portion": {"quantity_milli": 1.5}},
        {"portion": {"picture": "<svg>"}},
        {"portion": {"food_reference": "usda:../x"}},
        {"portion": {"unit_milligrams": None, "is_in_grams": True}},
        {"portion": {"numbers_from": "guess"}},
        {"portion": {"nutrients": {**EGG["nutrients"], "fiber_milligrams": -1}}},
        {"portion": {"nutrients": {"energy_calories": 1}}},
        {"extra": True},
    ],
)
def test_invalid_food_is_422_and_nothing_is_saved(values):
    client, store = make()
    assert refused(save(client, change(**values))) == INVALID
    assert store.entries == {}


def test_31_days_back_and_one_day_ahead_are_allowed():
    client, _ = make()
    for offset in (-31, 1):
        day = str(TODAY + timedelta(days=offset))
        assert save(client, change(local_date=day)).status_code == 200
    # The start page has 14 days; older ones are asked for.
    assert len(read(client).json()["entries"]) == 1
    old = client.get(
        PATH + "/entries", params={"start_date": "2026-12-18", "end_date": "2027-01-17"}
    )
    assert len(old.json()["entries"]) == 1
    for start, end in (("2026-12-17", "2027-01-17"), ("2027-01-18", "2027-01-17")):
        response = client.get(
            PATH + "/entries", params={"start_date": start, "end_date": end}
        )
        assert refused(response) == INVALID


def test_the_same_id_twice_in_one_request_and_too_many_are_refused():
    client, _ = make()
    egg = change()
    assert refused(save(client, egg, egg)) == INVALID
    assert refused(save(client)) == INVALID
    assert refused(save(client, *(change() for _ in range(31)))) == INVALID


def test_a_day_has_a_limit_and_changing_a_full_day_still_works():
    client, _ = make()
    entries = [change() for _ in range(80)]
    for start in range(0, 80, 20):
        assert save(client, *entries[start : start + 20]).status_code == 200
    assert refused(save(client, change())) == (409, "food_limit_reached")
    assert save(client, {**entries[0], "meal": "lunch"}).status_code == 200


def test_own_foods_and_saved_meals_can_be_kept_changed_and_deleted():
    client, _ = make()
    key = uuid4()
    food = {
        "name": "Grandma’s soup",
        "unit_name": "bowl",
        "unit_milligrams": None,
        "nutrients": {**EGG["nutrients"], "fiber_milligrams": None},
    }
    meal = {"name": "Office breakfast", "items": [EGG]}
    for kind, body, part in (
        ("own-foods", food, "own_foods"),
        ("meals", meal, "saved_meals"),
    ):
        path = f"{PATH}/{kind}/{key}"
        assert client.put(path, json=body).json() == {**body, "id": str(key)}
        renamed = {**body, "name": "New name"}
        assert client.put(path, json=renamed).status_code == 200
        assert read(client).json()[part] == [{**renamed, "id": str(key)}]
        for _ in range(2):
            assert client.delete(path).status_code == 204
        assert read(client).json()[part] == []
        assert refused(client.put(path, json={**body, "name": ""})) == INVALID
    empty = {"name": "Empty", "items": []}
    assert refused(client.put(f"{PATH}/meals/{key}", json=empty)) == INVALID


def test_nothing_of_another_account_is_seen_or_changed():
    client, store = make()
    egg = change()
    save(client, egg)
    _, entry = store.entries.pop(UUID(egg["id"]))
    store.entries[entry.id] = (uuid4(), entry)
    assert read(client).json()["entries"] == []
    assert refused(save(client, egg)) == (409, "food_conflict")
    client.delete(f"{PATH}/entries/{entry.id}")
    assert entry.id in store.entries


def test_everything_about_food_can_be_deleted_at_once():
    client, _ = make()
    save(client, change())
    client.put(f"{PATH}/meals/{uuid4()}", json={"name": "Lunch", "items": [EGG]})
    assert client.delete(PATH).status_code == 204
    body = read(client).json()
    assert (body["settings"], body["entries"], body["saved_meals"]) == (None, [], [])


def test_the_off_switch_is_off_by_default_and_hides_every_route():
    assert load_settings({"APP_ENV": "test"}).food_enabled is False
    with pytest.raises(ConfigurationError):
        load_settings({"APP_ENV": "test", "FOOD_ENABLED": "maybe"})
    client, store = make("false")
    answers = (
        read(client),
        save(client, change()),
        client.put(PATH + "/settings", json=GOALS),
        client.delete(PATH),
    )
    assert {refused(one) for one in answers} == {(404, "food_not_enabled")}
    assert store.settings == {}


def test_sign_in_and_onboarding_come_before_everything():
    for enabled in ("true", "false"):
        client, _ = make(enabled)
        client.headers.pop("Authorization")
        assert read(client).status_code == 401
        client, _ = make(enabled, complete=False)
        assert read(client).status_code == 403


def test_a_failed_save_is_a_safe_503_and_keeps_what_was_there():
    client, store = make()
    save(client, change())
    store.fail_commit = True
    assert refused(save(client, change())) == (503, "dependency_unavailable")
    assert len(read(client).json()["entries"]) == 1


def test_logs_hold_codes_only(caplog):
    caplog.set_level("INFO", logger="pos.food.persistence")
    client, _ = make(diagnostic=SafeFoodDiagnostic())
    save(client, change(note="secret"))
    assert [one.operation for one in caplog.records] == [
        "food_settings_save",
        "food_entries_save",
    ]
    logged = json.dumps([one.__dict__ for one in caplog.records], default=str)
    for private in ("Egg", "secret", "2027-01-18", "2000", "pork"):
        assert private not in logged


def test_a_wrong_timezone_is_refused():
    client, _ = make()
    assert refused(read(client, "Nowhere/City")) == INVALID
    assert refused(save(client, change(), zone="Nowhere/City")) == INVALID


def test_openapi_names_the_contract():
    schema = make()[0].get("/openapi.json").json()
    assert schema["x-pos-food-contract-version"] == "1.0"
    assert schema["paths"][PATH]["get"]["operationId"] == "get_food"
