"""Review: rules, HTTP contract, the off switch and privacy."""

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
import json
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import pytest

from app.application.review import ReviewService
from app.config import load_settings
from app.domain.focus import FocusDay
from app.domain.planning import PlanIntent, PlanItem, PlanMove
from app.domain.review import (
    Busy,
    Change,
    ChangeKind,
    FocusTop,
    ReviewUnavailableError,
    ReviewValidationError,
    bounds,
    clean,
    coming_days,
    path_of,
    paths,
)
from app.infrastructure.review import SafeReviewDiagnostic
from app.main import create_app
from tests.planning_support import fixture as account_fixture
from tests.test_onboarding_api import Sessions

AUTH = {"Authorization": "Bearer valid-token", "X-Request-ID": "review-test"}
PATH = "/api/v1/review"
ZONE = "America/New_York"
MONDAY = date(2027, 1, 18)
# Sunday evening in New York, already Monday in UTC.
NOW = datetime(2027, 1, 25, 1, tzinfo=UTC)


def item(account, title="Call the bank", day=MONDAY, done=None, item_id=None):
    created = datetime(2027, 1, 10, tzinfo=UTC)
    return PlanItem(
        item_id or uuid4(),
        account,
        PlanIntent(title, day, ZONE),
        done,
        created,
        done or created,
        3,
    )


class Store:
    def __init__(self):
        self.saved = {"weeks": {}, "days": {}, "out": set()}
        self.items, self.water, self.focus, self.fail_commit = [], [], [], False


class Unit:
    """In-memory storage for tests; never selected by runtime composition."""

    def __init__(self, store):
        self.store, self.reviews, self.committed = store, self, False

    def __enter__(self):
        self.before = deepcopy(self.store.saved)
        return self

    def __exit__(self, *_):
        if not self.committed:
            self.store.saved = self.before

    def commit(self):
        if self.store.fail_commit:
            raise ReviewUnavailableError("Commit failed")
        self.committed = True

    def lock_account(self, account_id): ...

    def review(self, account_id, start):
        return self.store.saved["weeks"].get((account_id, start))

    def save_review(self, account_id, start, value, now):
        self.store.saved["weeks"][(account_id, start)] = value

    def days(self, account_id, first, last):
        days = self.store.saved["days"].items()
        return [
            v
            for (a, day), v in sorted(days)
            if a == account_id and first <= day <= last
        ]

    def save_day(self, account_id, value, now):
        self.store.saved["days"][(account_id, value.local_date)] = value

    def left_out(self, account_id):
        return [code for a, code in self.store.saved["out"] if a == account_id]

    def leave_out(self, account_id, code, now):
        self.store.saved["out"].add((account_id, code))

    def bring_back(self, account_id, code):
        self.store.saved["out"].discard((account_id, code))

    def item(self, account_id, item_id):
        return next(
            (
                one
                for one in self.store.items
                if (one.user_account_id, one.id) == (account_id, item_id)
            ),
            None,
        )

    def moves(self, account_id, start, end):
        return []

    def tasks(self, account_id, days, instants, also):
        return [one for one in self.store.items if one.user_account_id == account_id]

    def busy(self, account_id, first, last):
        return {first: (Busy(NOW, None),)}

    def water(self, account_id, first, last):
        return self.store.water

    def focus(self, account_id, first, last):
        return self.store.focus

    def focus_top(self, account_id, first, last):
        return FocusTop("Slides", 3000) if self.store.focus else None

    def has_records_before(self, account_id, day):
        return False


def make(enabled="true", *, complete=True, diagnostic=None, water=True, focus=True):
    account, _, states, onboarding, _, plans = account_fixture()
    if not complete:
        states.clear()
    store = Store()
    client = TestClient(
        create_app(
            load_settings({"APP_ENV": "test", "REVIEW_ENABLED": enabled}),
            email_session_service=Sessions(account),
            onboarding_service=onboarding,
            plan_service=plans,
            review_service=ReviewService(
                lambda _: Unit(store),
                with_water=water,
                with_focus=focus,
                clock=lambda: NOW,
                diagnostic=diagnostic,
            ),
        ),
        raise_server_exceptions=False,
    )
    client.account = account
    return client, store


def read(client, start=MONDAY, zone=ZONE):
    return client.get(f"{PATH}/weeks/{start}", headers=AUTH, params={"timezone": zone})


def change(client, start=MONDAY, **changes):
    return client.patch(
        f"{PATH}/weeks/{start}", headers=AUTH, json={"timezone": ZONE, **changes}
    )


def answer_day(client, day="2027-01-24", **changes):
    return client.patch(
        f"{PATH}/days/{day}", headers=AUTH, json={"timezone": ZONE, **changes}
    )


# ---------- rules ----------


def moved(*days, item_id=None, step=1, first=NOW):
    account, own = uuid4(), item_id or uuid4()
    return [
        PlanMove(
            own, account, a, b, None, None, first + timedelta(minutes=index * step)
        )
        for index, (a, b) in enumerate(zip(days, days[1:]))
    ]


def day(number):
    return date(2027, 1, number)


@pytest.mark.parametrize(
    ("days", "path"),
    [
        ((18, 20, 21, 23), (18, 20, 21, 23)),
        # Undo is not a delay.
        ((18, 19, 18), ()),
        ((18, 20, 21, 20), (18, 20)),
        # Another time on the same day, and doing it earlier, are not delays either.
        ((18, 18), ()),
        ((20, 18), ()),
        ((20, 18, 19), (18, 19)),
        ((18, 23, 21), (18, 21)),
    ],
)
def test_only_putting_off_makes_a_path(days, path):
    assert path_of(moved(*map(day, days))) == tuple(map(day, path))


def test_the_move_of_a_review_is_a_decision_not_a_delay():
    own = uuid4()
    moves = moved(day(18), day(20), day(25), item_id=own)
    decided = Change(ChangeKind.PLAN, "Call", own, moves[-1].moved_at)
    assert paths(moves, [decided, None]) == {own: (day(18), day(20))}
    assert paths(moves, [])[own][-1] == day(25)


def test_a_week_has_its_real_length_when_the_clocks_change():
    start, end = bounds(date(2027, 3, 8), date(2027, 3, 14), ZoneInfo(ZONE))
    assert end - start == timedelta(hours=167)


def test_a_change_goes_to_the_next_week_and_never_to_a_day_that_is_over():
    assert coming_days(MONDAY, day(24))[0] == day(25)
    assert coming_days(MONDAY, day(27))[0] == day(28)
    assert len(coming_days(MONDAY, day(24))) == 7


def test_words_are_cleaned_and_a_note_keeps_its_lines():
    assert clean("  a \n b ", 10) == "a b"
    assert clean(" a\r\nb ", 10, lines=True) == "a\nb"
    assert clean("   ", 10) is None
    for bad in ("x" * 11, "a\x00"):
        with pytest.raises(ReviewValidationError):
            clean(bad, 10, lines=True)


# ---------- reading ----------


def test_a_week_with_nothing_says_nothing():
    answer = read(make()[0])
    assert answer.status_code == 200
    body = answer.json()
    assert body.pop("coming_days")[0] == {
        "local_date": "2027-01-25",
        "busy": [{"start_at": "2027-01-25T01:00:00Z", "end_at": None}],
    }
    assert body == {
        "contract_version": "1.0",
        # The day follows the timezone: in UTC it is Monday already.
        "local_date": "2027-01-24",
        "week_start": "2027-01-18",
        "week_end": "2027-01-24",
        "has_earlier": False,
        "task_count": 0,
        "tasks": [],
        "water": {"glass_count": 8, "days": []},
        "focus": {"days": [], "top": None},
        "days": [],
        "review": None,
        "before": {"review": None, "change_item": None},
        "left_out": [],
    }


def test_facts_come_as_they_are_and_missing_days_stay_missing():
    client, store = make()
    store.items = [item(client.account), item(uuid4(), "Not mine")]
    store.water = [(day(20), 5), (day(18), 8)]
    store.focus = [FocusDay(day(18), 1500, 1)]
    body = read(client).json()
    assert [task["item"]["title"] for task in body["tasks"]] == ["Call the bank"]
    assert body["water"]["days"] == [
        {"local_date": "2027-01-18", "filled_count": 8},
        {"local_date": "2027-01-20", "filled_count": 5},
    ]
    assert body["focus"]["top"] == {"title": "Slides", "focused_seconds": 3000}


def test_a_part_that_is_switched_off_is_not_an_empty_one():
    client, store = make(water=False, focus=False)
    store.water = [(day(18), 8)]
    body = read(client).json()
    assert (body["water"], body["focus"]) == (None, None)


@pytest.mark.parametrize(
    "start", ["2027-01-19", "2027-01-25", "2027-02-01", "nope", "1999-12-27"]
)
def test_a_week_starts_on_a_monday_and_has_begun(start):
    answer = read(make()[0], start)
    assert (answer.status_code, answer.json()["code"]) == (
        422,
        "request_validation_failed",
    )


# ---------- answering ----------


def test_answers_are_kept_one_by_one():
    client, _ = make()
    change(client, proud={"key": "task:1", "title": "Send the report"})
    change(client, note=" Good week.\nReally. ")
    body = change(client, reason={"code": "no_time"}, observation="morning").json()
    assert body == read(client).json()
    assert body["review"] == {
        "proud": {"key": "task:1", "title": "Send the report"},
        "reason": {"plan_item_id": None, "code": "no_time", "text": None},
        "note": "Good week.\nReally.",
        "observation": "morning",
        "change": None,
        "reviewed_at": None,
    }
    assert change(client, proud=None).json()["review"]["proud"] is None
    assert change(client, reason=None).json()["review"]["reason"] is None


def test_a_yes_is_remembered_and_checked_a_week_later():
    client, store = make()
    mine = item(client.account, day=day(25))
    store.items = [mine]
    body = change(
        client,
        change={"kind": "plan", "title": "Call the bank", "plan_item_id": str(mine.id)},
        is_reviewed=True,
    ).json()
    assert body["review"]["change"]["plan_item_id"] == str(mine.id)
    assert body["review"]["reviewed_at"] == "2027-01-25T01:00:00Z"
    kept = store.saved["weeks"][(client.account, MONDAY)].change
    assert kept.item_moved_at == mine.updated_at
    # Seen from the week before, so the test needs no other clock.
    store.saved["weeks"][(client.account, day(11))] = store.saved["weeks"].pop(
        (client.account, MONDAY)
    )
    store.items = [item(client.account, day=day(25), done=NOW, item_id=mine.id)]
    before = read(client).json()["before"]
    assert before["review"]["change"]["title"] == "Call the bank"
    assert before["change_item"]["completed_at"] == "2027-01-25T01:00:00Z"
    store.items = []
    gone = read(client).json()["before"]
    assert (gone["change_item"], gone["review"]["change"]["title"]) == (
        None,
        "Call the bank",
    )


def test_a_review_can_be_taken_back():
    client, _ = make()
    change(client, change={"kind": "none"}, is_reviewed=True)
    body = change(client, change=None, is_reviewed=False).json()["review"]
    assert (body["change"], body["reviewed_at"]) == (None, None)


def test_someone_elses_task_is_never_linked():
    client, store = make()
    foreign = item(uuid4())
    store.items = [foreign]
    body = change(
        client,
        change={"kind": "plan", "title": "Call", "plan_item_id": str(foreign.id)},
        reason={"code": "no_time", "plan_item_id": str(foreign.id)},
    ).json()["review"]
    assert body["change"]["plan_item_id"] is None
    assert body["reason"]["plan_item_id"] is None


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"note": "x" * 401},
        {"note": "a\x00"},
        {"proud": {"key": "a", "title": " "}},
        {"proud": {"key": "a"}},
        {"reason": {"code": "lazy"}},
        {"observation": "Not a code"},
        {"change": {"kind": "plan"}},
        {"change": {"kind": "other", "title": "x"}},
        {"is_reviewed": "yes"},
        {"note": "a", "timezone": "Nowhere/City"},
        {"reviewed_at": "2027-01-18T00:00:00Z"},
    ],
)
def test_unclear_answers_are_422_and_change_nothing(changes):
    client, store = make()
    answer = change(client, **changes)
    assert (answer.status_code, answer.json()["code"]) == (
        422,
        "request_validation_failed",
    )
    assert store.saved["weeks"] == {}


def test_the_evening_question():
    client, _ = make()
    answer_day(client, good_title="Team demo")
    body = answer_day(client, note="Slept badly").json()
    assert body["days"] == [
        {"local_date": "2027-01-24", "good_title": "Team demo", "note": "Slept badly"}
    ]
    assert body["week_start"] == "2027-01-18"
    for bad in ("2027-01-25", "2026-12-20"):
        assert answer_day(client, bad, note="x").status_code == 422


def test_what_is_not_right_is_left_out_until_it_is_brought_back():
    client, _ = make()

    def leave(value, code="morning"):
        return client.put(
            f"{PATH}/observations/{code}",
            headers=AUTH,
            json={"timezone": ZONE, "week_start": str(MONDAY), "is_left_out": value},
        )

    leave(True)
    assert leave(True).json()["left_out"] == ["morning"]
    assert leave(False).json()["left_out"] == []
    assert leave(True, "Not-a-code").status_code == 422


# ---------- safety ----------


def test_the_off_switch_is_off_by_default_and_hides_every_route():
    assert load_settings({"APP_ENV": "test"}).review_enabled is False
    client, store = make("false")
    assert {
        (r.status_code, r.json()["code"])
        for r in (read(client), change(client, note="a"), answer_day(client, note="a"))
    } == {(404, "review_not_enabled")}
    assert store.saved["weeks"] == {}


def test_sign_in_and_onboarding_come_before_everything():
    for enabled in ("true", "false"):
        client, _ = make(enabled)
        assert (
            client.get(f"{PATH}/weeks/{MONDAY}", params={"timezone": ZONE}).status_code
            == 401
        )
        assert read(make(enabled, complete=False)[0]).status_code == 403


def test_a_failed_save_is_a_safe_503():
    client, store = make()
    store.fail_commit = True
    answer = change(client, note="a")
    assert (answer.status_code, answer.json()["code"]) == (
        503,
        "dependency_unavailable",
    )
    assert store.saved["weeks"] == {}


def test_logs_hold_codes_only(caplog):
    caplog.set_level("INFO", logger="pos.review.persistence")
    client, _ = make(diagnostic=SafeReviewDiagnostic())
    change(client, note="Private words", reason={"code": "no_energy"})
    (record,) = caplog.records
    assert (record.operation, record.outcome) == ("review_week_change", "succeeded")
    logged = json.dumps(record.__dict__, default=str)
    assert "Private" not in logged and "no_energy" not in logged


def test_openapi_names_every_operation():
    schema = make()[0].get("/openapi.json").json()
    week = schema["paths"][PATH + "/weeks/{week_start}"]
    assert week["get"]["operationId"] == "get_review_week"
    assert week["patch"]["operationId"] == "change_review_week"
    assert schema["x-pos-review-contract-version"] == "1.0"
