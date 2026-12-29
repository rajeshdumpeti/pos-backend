"""Workout rules: facts are kept, repeated requests are safe, history never changes."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from uuid import uuid4

import pytest

from app.domain.workouts import (
    MAX_WORKOUTS_A_DAY,
    DayChange,
    DayChoiceKind,
    DaySetupIntent,
    Measure,
    RestFeeling,
    SetupChange,
    SetupExercise,
    WorkoutConflictError,
    WorkoutLimitError,
    WorkoutNotFoundError,
    WorkoutPlanNotFoundError,
    WorkoutSet,
    WorkoutUnavailableError,
    WorkoutValidationError,
)
from tests.workouts_support import (
    BENCH,
    MONDAY,
    PUSH_UP,
    RID,
    SQUAT,
    STEPS,
    WALK,
    ZONE,
    done,
    entry,
    fixture,
    plan_intent,
    planned,
    session,
    workout_intent,
)

DAY = timedelta(days=1)


def save_plan(service, account, intent=None, version=None, start_over=False):
    return service.save_plan(
        account,
        intent or plan_intent(),
        expected_version=version,
        start_over=start_over,
        timezone=ZONE,
        request_id=RID,
    )


def save(service, account, intent, workout_id=None, version=None):
    return service.save_workout(
        account,
        workout_id or uuid4(),
        intent,
        expected_version=version,
        timezone=ZONE,
        request_id=RID,
    )


def edited(plan, **changes):
    """The plan as the app would send it back."""
    return plan_intent(
        **{
            "sessions": tuple(
                session(item.name, *item.exercises, id=item.id)
                for item in plan.sessions
            ),
            **changes,
        }
    )


# ----------------------------------------------------------------------------- plan


def test_a_new_account_has_an_empty_overview():
    account, _, _, service = fixture()
    overview = service.overview(account, ZONE, RID)
    assert (overview.today, overview.plan, overview.recent) == (MONDAY, None, ())
    assert (overview.has_more, overview.choices, overview.rest_notes) == (False, (), ())


def test_create_edit_and_delete_a_plan():
    account, _, clock, service = fixture()
    plan = save_plan(service, account).plan
    assert (plan.version, plan.weekdays) == (1, (1, 3, 5))
    assert [item.name for item in plan.sessions] == ["Upper body", "Legs"]

    clock.forward(2)
    changed = save_plan(
        service,
        account,
        edited(
            plan,
            weekdays=(2, 4),
            sessions=(
                session("Leg day", *plan.sessions[1].exercises, id=plan.sessions[1].id),
                session("Pull", planned(BENCH)),
            ),
        ),
        version=1,
    ).plan
    assert changed.version == 2
    assert changed.id == plan.id
    # A kept session keeps its ID, because finished workouts point at it.
    assert changed.sessions[0].id == plan.sessions[1].id
    assert changed.sessions[0].name == "Leg day"
    # The first two days keep their old training days.
    assert [(s.from_date, s.weekdays) for s in changed.schedules] == [
        (MONDAY, (1, 3, 5)),
        (MONDAY + 2 * DAY, (2, 4)),
    ]
    assert changed.rotation_from == plan.rotation_from

    gone = service.delete_plan(account, 2, ZONE, RID)
    assert gone.plan is None
    with pytest.raises(WorkoutPlanNotFoundError):
        service.delete_plan(account, 2, ZONE, RID)


def test_changing_days_twice_on_one_day_keeps_one_schedule():
    account, _, _, service = fixture()
    plan = save_plan(service, account).plan
    plan = save_plan(service, account, edited(plan, weekdays=(2,)), 1).plan
    plan = save_plan(service, account, edited(plan, weekdays=(6,)), 2).plan
    assert [(s.from_date, s.weekdays) for s in plan.schedules] == [(MONDAY, (6,))]


def test_the_same_plan_again_is_not_a_conflict_but_another_one_is():
    account, _, _, service = fixture()
    first = save_plan(service, account).plan
    # The answer was lost, so the phone sends its first plan again.
    assert save_plan(service, account).plan == first
    with pytest.raises(WorkoutConflictError):
        save_plan(service, account, plan_intent(weekdays=(7,)))
    save_plan(service, account, edited(first, weekdays=(7,)), 1)
    assert (
        save_plan(service, account, edited(first, weekdays=(7,)), 1).plan.version == 2
    )
    with pytest.raises(WorkoutConflictError):
        save_plan(service, account, edited(first, weekdays=(6,)), 1)
    with pytest.raises(WorkoutConflictError):
        service.delete_plan(account, 1, ZONE, RID)


def test_start_over_makes_a_new_plan_with_a_new_turn():
    account, _, clock, service = fixture()
    first = save_plan(service, account).plan
    clock.forward()
    second = save_plan(service, account, edited(first), 1, start_over=True).plan
    assert second.id != first.id
    assert second.version == 1
    assert {s.id for s in second.sessions}.isdisjoint({s.id for s in first.sessions})
    assert second.rotation_from > first.rotation_from


@pytest.mark.parametrize(
    "changes",
    [
        {"weekdays": ()},
        {"weekdays": (0,)},
        {"weekdays": (8,)},
        {"sessions": ()},
        {"sessions": tuple(session(f"S{n}", planned(BENCH)) for n in range(8))},
        {"sessions": (session("Empty"),)},
        {"sessions": (session(" ", planned(BENCH)),)},
        {"sessions": (session("Bad\x00", planned(BENCH)),)},
        {"sessions": (session("Twice", planned(BENCH), planned(BENCH)),)},
        {"sessions": (session("Zero", planned(BENCH, sets=0)),)},
        {"sessions": (session("Many", planned(BENCH, sets=11)),)},
        {"sessions": (session("None", planned(BENCH, target=0)),)},
        {"sessions": (session("True", planned(BENCH, target=True)),)},
        {"sessions": (session("Load", planned(PUSH_UP, start=1_000)),)},
        {"sessions": (session("Heavy", planned(BENCH, start=500_001)),)},
        {"sessions": (session("Key", planned(replace(BENCH, key="Bench!"))),)},
        {"sessions": (session("Long", planned(replace(BENCH, name="x" * 61))),)},
        {"sessions": (session("Ghost", planned(BENCH), id=uuid4()),)},
    ],
)
def test_a_wrong_plan_is_refused_and_nothing_changes(changes):
    account, store, _, service = fixture()
    before = save_plan(service, account).plan
    with pytest.raises(WorkoutValidationError):
        save_plan(service, account, plan_intent(**changes), 1)
    assert store.plans[account] == before


# ----------------------------------------------------------------------------- workouts


def test_a_workout_keeps_plan_and_reality_apart():
    account, _, _, service = fixture()
    plan = save_plan(service, account).plan
    result = save(
        service,
        account,
        workout_intent(
            MONDAY,
            entry(sets=done(12, 10, None, load=42_500)),
            entry(
                PUSH_UP,
                sets=done(15),
                planned_set_count=3,
                replaces_key="dip",
                replaces_name="Chair dip",
            ),
            entry(SQUAT, sets=(), is_skipped=True),
            note="  Felt good \n",
            plan_session_id=plan.sessions[0].id,
            takes_plan_turn=True,
        ),
    )
    bench, push_up, squat = result.entries
    assert (bench.target_load_grams, bench.target_amount) == (40_000, 12)
    assert bench.sets == (
        WorkoutSet(12, 42_500),
        WorkoutSet(10, 42_500),
        WorkoutSet(None),
    )
    assert (push_up.replaces_key, push_up.replaces_name) == ("dip", "Chair dip")
    assert (squat.is_skipped, squat.is_done) == (True, False)
    assert result.note == "Felt good"
    assert (result.plan_session_position, result.takes_plan_turn) == (0, True)
    assert service.get(account, result.id, RID) == result
    assert service.overview(account, ZONE, RID).recent == (result,)


def test_sending_the_same_workout_many_times_stores_it_once():
    account, store, clock, service = fixture()
    workout_id, intent = uuid4(), workout_intent()
    first = save(service, account, intent, workout_id)
    clock.forward(3)
    assert save(service, account, intent, workout_id) == first
    assert len(store.workouts) == 1


def test_a_correction_needs_the_version_that_was_read():
    account, _, _, service = fixture()
    plan = save_plan(service, account).plan
    intent = workout_intent(plan_session_id=plan.sessions[1].id, takes_plan_turn=True)
    first = save(service, account, intent)
    better = replace(intent, entries=(entry(sets=done(12, 12, 11, load=40_000)),))
    with pytest.raises(WorkoutConflictError):
        save(service, account, better, first.id)
    # A correction can never take or give back the plan's turn.
    fixed = save(
        service,
        account,
        replace(better, plan_session_id=None, takes_plan_turn=False),
        first.id,
        1,
    )
    assert (fixed.version, fixed.entries[0].sets[2].amount) == (2, 11)
    assert (fixed.takes_plan_turn, fixed.plan_session_position) == (True, 1)
    assert save(service, account, better, first.id, 1) == fixed
    with pytest.raises(WorkoutNotFoundError):
        save(service, account, intent, uuid4(), 1)


def test_a_workout_without_signal_survives_a_changed_plan():
    account, _, clock, service = fixture()
    plan = save_plan(service, account).plan
    intent = workout_intent(plan_session_id=plan.sessions[0].id, takes_plan_turn=True)
    save_plan(
        service,
        account,
        edited(plan, sessions=(session("Only legs", planned(SQUAT)),)),
        1,
    )
    clock.forward(5)
    saved = save(service, account, intent)
    assert (saved.plan_session_id, saved.takes_plan_turn) == (None, False)
    assert saved.local_date == MONDAY


def test_removing_a_session_keeps_the_history_and_the_turn():
    account, _, _, service = fixture()
    plan = save_plan(service, account).plan
    saved = save(
        service,
        account,
        workout_intent(plan_session_id=plan.sessions[1].id, takes_plan_turn=True),
    )
    service.delete_plan(account, 1, ZONE, RID)
    kept = service.get(account, saved.id, RID)
    assert kept.plan_session_id is None
    assert (kept.plan_session_position, kept.takes_plan_turn) == (1, True)


@pytest.mark.parametrize(
    "changes",
    [
        {"entries": ()},
        {"entries": (entry(sets=()),)},
        {"entries": (entry(sets=done(None, None)),)},
        {"entries": (entry(sets=done(*[1] * 21)),)},
        {"entries": (entry(sets=(WorkoutSet(None, 40_000),)),)},
        {"entries": (entry(sets=(WorkoutSet(0, 40_000),)),)},
        {"entries": (entry(sets=(WorkoutSet(1_001, 40_000),)),)},
        {"entries": (entry(sets=(WorkoutSet(5, 40_000, 100),)),)},
        {"entries": (entry(PUSH_UP, sets=done(5, load=1_000)),)},
        {"entries": (entry(WALK, sets=done(30, distance=300_001)),)},
        {"entries": (entry(replaces_key="dip"),)},
        {"entries": tuple(entry() for _ in range(31))},
        {"name": ""},
        {"note": "x" * 301},
        {"finished_at": datetime(2027, 1, 18, 21, tzinfo=UTC)},
        {"finished_at": datetime(2027, 1, 20, 23, tzinfo=UTC)},
        {"started_at": datetime(2027, 1, 18, 22)},
        {"local_date": MONDAY + 2 * DAY},
        {"local_date": MONDAY - 367 * DAY},
        {"takes_plan_turn": True},
    ],
)
def test_a_wrong_workout_is_refused(changes):
    account, store, _, service = fixture()
    with pytest.raises(WorkoutValidationError):
        save(service, account, workout_intent(**changes))
    assert store.workouts == {}


def test_a_walk_has_minutes_and_maybe_a_distance():
    account, _, _, service = fixture()
    walk = entry(WALK, sets=done(30, distance=2_400), target_amount=30, goal_amount=30)
    unknown = entry(WALK, sets=done(20), target_amount=30, goal_amount=30)
    saved = save(service, account, workout_intent(MONDAY, walk, unknown))
    assert saved.entries[0].sets[0].distance_meters == 2_400
    assert saved.entries[1].sets[0].distance_meters is None


def test_a_wrong_phone_clock_of_one_day_costs_nothing():
    account, _, _, service = fixture()
    assert save(service, account, workout_intent(MONDAY + DAY)).version == 1


def test_a_day_holds_several_workouts_up_to_a_limit():
    account, _, _, service = fixture()
    for _ in range(MAX_WORKOUTS_A_DAY):
        save(service, account, workout_intent())
    with pytest.raises(WorkoutLimitError):
        save(service, account, workout_intent())


def test_deleting_a_workout():
    account, _, _, service = fixture()
    saved = save(service, account, workout_intent())
    service.delete_workout(account, saved.id, RID)
    for action in (service.get, service.delete_workout):
        with pytest.raises(WorkoutNotFoundError):
            action(account, saved.id, RID)


def test_history_pages_never_repeat_or_lose_a_workout():
    account, _, clock, service = fixture()
    clock.forward(60)
    same = datetime(2027, 1, 18, 22, tzinfo=UTC)
    for offset in range(45):
        day = MONDAY + (offset // 3) * DAY
        intent = workout_intent(day)
        if offset < 6:
            intent = replace(intent, started_at=same, finished_at=same)
        save(service, account, intent)
    overview = service.overview(account, ZONE, RID)
    assert (len(overview.recent), overview.has_more) == (40, True)
    seen, cursor = [], None
    while True:
        page = service.history(account, 7, cursor, RID)
        seen += [item.id for item in page.items]
        cursor = page.next_cursor
        if not page.has_more:
            break
    assert len(seen) == len(set(seen)) == 45
    assert seen[:40] == [item.id for item in overview.recent]
    for wrong in ("x", "", "e30", "A" * 1025):
        with pytest.raises(WorkoutValidationError):
            service.history(account, 7, wrong, RID)
    # A page marker belongs to one account.
    marker = service.history(account, 7, None, RID).next_cursor
    with pytest.raises(WorkoutValidationError):
        service.history(uuid4(), 7, marker, RID)


# ----------------------------------------------------------------------------- days


def test_move_skip_and_take_back():
    account, _, _, service = fixture()
    plan = save_plan(service, account).plan
    legs = plan.sessions[1].id
    moved = service.change_days(
        account,
        (
            DayChange(MONDAY, DayChoiceKind.MOVED),
            DayChange(MONDAY + DAY, DayChoiceKind.ADDED),
            DayChange(MONDAY + 2 * DAY, DayChoiceKind.SKIPPED, legs),
        ),
        ZONE,
        RID,
    )
    assert [(c.local_date, c.kind.value) for c in moved.choices] == [
        (MONDAY, "moved"),
        (MONDAY + DAY, "added"),
        (MONDAY + 2 * DAY, "skipped"),
    ]
    assert (
        moved.choices[2].plan_session_id,
        moved.choices[2].plan_session_position,
    ) == (
        legs,
        1,
    )
    back = service.change_days(
        account, (DayChange(MONDAY, None), DayChange(MONDAY + DAY, None)), ZONE, RID
    )
    assert [c.local_date for c in back.choices] == [MONDAY + 2 * DAY]


def test_a_repeated_skip_keeps_the_moment_it_was_decided():
    account, _, clock, service = fixture()
    plan = save_plan(service, account).plan
    skip = (DayChange(MONDAY, DayChoiceKind.SKIPPED, plan.sessions[0].id),)
    first = service.change_days(account, skip, ZONE, RID).choices
    clock.minutes = 30
    assert service.change_days(account, skip, ZONE, RID).choices == first
    other = (DayChange(MONDAY, DayChoiceKind.SKIPPED, plan.sessions[1].id),)
    assert service.change_days(account, other, ZONE, RID).choices[0].decided_at > (
        first[0].decided_at
    )


def test_day_changes_are_all_or_nothing():
    account, store, _, service = fixture()
    with pytest.raises(WorkoutPlanNotFoundError):
        service.change_days(
            account, (DayChange(MONDAY, DayChoiceKind.MOVED),), ZONE, RID
        )
    save_plan(service, account)
    good = DayChange(MONDAY, DayChoiceKind.MOVED)
    for wrong, error in (
        (DayChange(MONDAY + DAY, DayChoiceKind.SKIPPED), WorkoutValidationError),
        (DayChange(MONDAY + DAY, DayChoiceKind.SKIPPED, uuid4()), WorkoutConflictError),
        (DayChange(MONDAY + DAY, DayChoiceKind.ADDED, uuid4()), WorkoutValidationError),
        (DayChange(MONDAY, DayChoiceKind.ADDED), WorkoutValidationError),
        (DayChange(MONDAY + 31 * DAY, DayChoiceKind.ADDED), WorkoutValidationError),
    ):
        with pytest.raises(error):
            service.change_days(account, (good, wrong), ZONE, RID)
    assert store.choices == {}


def test_rest_notes_can_be_changed_and_removed():
    account, _, _, service = fixture()

    def note(feeling, text, day=MONDAY):
        return service.save_rest_note(account, day, feeling, text, ZONE, RID).rest_notes

    assert note(RestFeeling.VERY_SORE, " Legs ")[0].note == "Legs"
    assert note(RestFeeling.FRESH, None)[0].feeling is RestFeeling.FRESH
    assert note(None, "  ") == ()
    assert note(None, None) == ()
    for day in (MONDAY + DAY, MONDAY - 31 * DAY):
        with pytest.raises(WorkoutValidationError):
            note(RestFeeling.FRESH, None, day)


def test_the_person_can_overrule_the_coach():
    account, _, _, service = fixture()

    def target(amount, load):
        return service.save_next_target(
            account, "bench_press", amount, load, ZONE, RID
        ).next_targets

    assert target(10, 42_500)[0].load_grams == 42_500
    assert [(t.target_amount, t.load_grams) for t in target(12, 40_000)] == [
        (12, 40_000)
    ]
    assert (
        service.delete_next_target(account, "bench_press", ZONE, RID).next_targets == ()
    )
    for amount, load in ((0, 1), (10, -1), (10, 500_001)):
        with pytest.raises(WorkoutValidationError):
            target(amount, load)
    with pytest.raises(WorkoutValidationError):
        service.save_next_target(account, "Bad key", 10, None, ZONE, RID)


# ----------------------------------------------------------------------------- safety


def test_accounts_never_see_or_touch_each_other():
    account, _, _, service = fixture()
    other = uuid4()
    save_plan(service, account)
    saved = save(service, account, workout_intent())
    service.save_rest_note(account, MONDAY, RestFeeling.FRESH, None, ZONE, RID)
    service.save_next_target(account, "bench_press", 10, None, ZONE, RID)
    empty = service.overview(other, ZONE, RID)
    assert (empty.plan, empty.recent, empty.rest_notes, empty.next_targets) == (
        None,
        (),
        (),
        (),
    )
    with pytest.raises(WorkoutNotFoundError):
        service.get(other, saved.id, RID)
    with pytest.raises(WorkoutNotFoundError):
        service.delete_workout(other, saved.id, RID)
    with pytest.raises(WorkoutConflictError):
        save(service, other, workout_intent(), saved.id)
    assert service.get(account, saved.id, RID) == saved


def test_a_failed_save_leaves_nothing_behind():
    account, store, _, service = fixture()
    store.fail_commit = True
    with pytest.raises(WorkoutUnavailableError):
        save_plan(service, account)
    with pytest.raises(WorkoutUnavailableError):
        save(service, account, workout_intent())
    assert (store.plans, store.workouts) == ({}, {})


def test_today_follows_the_persons_timezone():
    account, _, _, service = fixture()
    assert service.overview(account, "Pacific/Auckland", RID).today == date(2027, 1, 19)
    with pytest.raises(WorkoutValidationError):
        service.overview(account, "Mars/Base", RID)


def test_measures_have_their_own_limits():
    assert replace(BENCH, measure=Measure.SECONDS).amount(3_600) == 3_600
    with pytest.raises(WorkoutValidationError):
        replace(BENCH, measure=Measure.MINUTES).amount(1_441)
    assert STEPS.amount(30_000) == 30_000
    with pytest.raises(WorkoutValidationError):
        STEPS.amount(30_001)
    # The API lets the largest number of any measure through, so the domain has to stop this one.
    with pytest.raises(WorkoutValidationError):
        replace(BENCH, measure=Measure.REPS).amount(6_000)


def test_a_walk_can_be_counted_in_steps_but_has_no_distance():
    account, _, _, service = fixture()
    walk = entry(STEPS, sets=done(6_400), target_amount=6_000, goal_amount=6_000)
    saved = save(service, account, workout_intent(MONDAY, walk))
    assert saved.entries[0].sets[0].amount == 6_400
    with pytest.raises(WorkoutValidationError):
        save(
            service,
            account,
            workout_intent(
                MONDAY,
                entry(
                    STEPS,
                    sets=done(6_400, distance=4_000),
                    target_amount=6_000,
                    goal_amount=6_000,
                ),
            ),
        )


# ------------------------------------------------------------------ a prepared day


def test_a_setup_never_changes_the_plan_and_follows_it():
    account, _, clock, service = fixture()
    plan = save_plan(service, account).plan
    legs = plan.sessions[1].id
    curl = SetupExercise(SetupChange.ADDED, BENCH, 3, 10)

    def prepare(day=MONDAY, **values):
        return service.save_day_setup(account, day, DaySetupIntent(**values), ZONE, RID)

    first = prepare(plan_session_id=legs, exercises=(curl,))
    assert first.plan == plan
    # A later "not today" counts more, and preparing the day again counts more than that.
    clock.minutes = 5
    again = prepare(plan_session_id=legs, exercises=(curl,))
    assert again.day_setups[0].set_at > first.day_setups[0].set_at
    assert [
        item.local_date
        for item in prepare(MONDAY + timedelta(days=7), start_time=time(6)).day_setups
    ] == [
        MONDAY,
        MONDAY + timedelta(days=7),
    ]
    # The session goes, what was added stays.
    kept = save_plan(
        service,
        account,
        edited(
            plan,
            sessions=(session("Upper body", planned(BENCH), id=plan.sessions[0].id),),
        ),
        1,
    ).day_setups[0]
    assert (kept.plan_session_id, kept.exercises) == (None, (curl,))
    clock.forward()
    with pytest.raises(WorkoutValidationError):
        prepare(start_time=time(18))


def test_a_setup_refuses_wrong_values():
    for wrong in (
        DaySetupIntent(start_time=time(18, 0, 5)),
        DaySetupIntent(start_time=time(18, tzinfo=UTC)),
        DaySetupIntent(
            exercises=(SetupExercise(SetupChange.ADDED, PUSH_UP, 3, 10, 5),)
        ),
        DaySetupIntent(
            exercises=(SetupExercise(SetupChange.ADDED, BENCH, 2, 10, None, (1,)),)
        ),
        DaySetupIntent(exercises=(SetupExercise(SetupChange.ADDED, BENCH, 2, 10),) * 2),
    ):
        with pytest.raises(WorkoutValidationError):
            wrong.normalized()
