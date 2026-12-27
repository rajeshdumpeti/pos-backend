"""Programs rules: scoring, weeks, logging window, pause, edit, end."""

from dataclasses import replace
from datetime import date, time, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.application.programs import DayLog, HabitEdit, ProgramEdit
from app.domain.programs import (
    DayState,
    HabitKind,
    HabitTarget,
    HabitUnit,
    Mood,
    ProgramAlreadyActiveError,
    ProgramConflictError,
    ProgramIdempotencyConflictError,
    ProgramNotFoundError,
    ProgramStateError,
    ProgramStatus,
    ProgramValidationError,
    TargetKind,
    WeekResult,
)
from tests.programs_support import START, ZONE, fixture, habit, intent

RID = "programs-test"


class Run:
    """One account walking through its program day by day."""

    def __init__(self, day=START, **changes):
        self.account, self.store, self.clock, self.service = fixture(day)
        self.view = self.service.create(
            self.account, intent(**changes), ZONE, "key-1", RID
        )

    @property
    def program(self):
        return self.view.program

    def ids(self, *names):
        return [
            next(h.id for h in self.program.active_habits if h.intent.name == name)
            for name in names
        ]

    def log(self, *done, day=None, **changes):
        self.view = self.service.log_day(
            self.account,
            self.program.id,
            day or self.clock.day,
            DayLog(marks=tuple((i, True) for i in self.ids(*done)), **changes),
            ZONE,
            RID,
        )
        return self.view

    def act(self, name):
        self.view = getattr(self.service, name)(
            self.account, self.program.id, self.program.version, ZONE, RID
        )
        return self.view

    def edit(self, *items, name="Reset", check_in_time=None):
        self.view = self.service.edit(
            self.account,
            self.program.id,
            self.program.version,
            ProgramEdit(name, check_in_time, tuple(items)),
            ZONE,
            RID,
        )
        return self.view

    def kept(self, name, **changes):
        item = next(h for h in self.program.active_habits if h.intent.name == name)
        return HabitEdit(item.id, replace(item.intent, **changes))

    def week(self, number):
        return self.service.week(self.account, self.program.id, number, ZONE, RID)


ALL = ("Sleep on time", "Workout", "Walk", "Read")


# ------------------------------------------------------------------ validation


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "   "},
        {"name": "x" * 61},
        {"name": "bad\x07name"},
        {"length_weeks": 0},
        {"length_weeks": 27},
        {"habits": ()},
        {"habits": (habit("One", 9),)},
        {"habits": (habit("One", 6), habit("Two", 5))},
        {"habits": tuple(habit(str(i), 1) for i in range(11))},
        {"habits": (habit("One", 10, weekdays=()),)},
        {"habits": (habit("One", 10, weekdays=(0, 8)),)},
        {"habits": (habit("One", 10, unit=HabitUnit.PAGES),)},
        {"habits": (habit("One", 10, target_kind=TargetKind.AMOUNT),)},
        {
            "habits": (
                habit(
                    "Late start",
                    10,
                    target_kind=TargetKind.AMOUNT,
                    unit=HabitUnit.PAGES,
                    targets=(HabitTarget(2, 10),),
                ),
            )
        },
        {
            "habits": (
                habit(
                    "After the end",
                    10,
                    target_kind=TargetKind.AMOUNT,
                    unit=HabitUnit.PAGES,
                    targets=(HabitTarget(1, 10), HabitTarget(3, 20)),
                ),
            )
        },
        {"start_date": START - timedelta(days=1)},
        {"start_date": START + timedelta(days=91)},
    ],
)
def test_invalid_programs_are_rejected(changes):
    account, store, _, service = fixture()
    with pytest.raises(ProgramValidationError):
        service.create(account, intent(**changes), ZONE, "key", RID)
    assert not store.programs


def test_unknown_timezone_and_bad_key_are_rejected():
    account, _, _, service = fixture()
    with pytest.raises(ProgramValidationError):
        service.create(account, intent(), "Mars/Base", "key", RID)
    with pytest.raises(ProgramValidationError):
        service.create(account, intent(), ZONE, "not a key", RID)


def test_thirteen_weeks_from_january_second_ends_april_second():
    run = Run(length_weeks=13)
    assert run.program.end_date == date(2027, 4, 2)
    assert len(run.view.weeks) == 13


# ------------------------------------------------------------------ creation


def test_creation_is_idempotent_and_only_one_program_can_be_open():
    run = Run()
    again = run.service.create(run.account, intent(), ZONE, "key-1", RID)
    assert again.program.id == run.program.id
    with pytest.raises(ProgramIdempotencyConflictError):
        run.service.create(run.account, intent(name="Other"), ZONE, "key-1", RID)
    with pytest.raises(ProgramAlreadyActiveError):
        run.service.create(run.account, intent(name="Other"), ZONE, "key-2", RID)
    assert len(run.store.programs) == 1


def test_a_replay_still_answers_after_the_start_date_has_passed():
    run = Run()
    run.clock.forward(3)
    again = run.service.create(run.account, intent(), ZONE, "key-1", RID)
    assert again.program.id == run.program.id


# ------------------------------------------------------------------ logging and score


def test_rest_days_earn_points_but_a_day_counts_only_once_logged():
    run = Run()  # January 2, 2027 is a Saturday: no workout.
    today = run.view.loggable[-1]
    assert (today.score, run.program.days) == (4, ())
    assert run.view.current_week.logged_days == 0
    run.log("Walk")
    assert run.view.loggable[-1].score == 7
    assert run.view.current_week.logged_days == 1


def test_logging_changes_only_what_is_given_and_clearing_unlogs_the_day():
    run = Run()
    run.log("Walk", food_note="  Eggs\nand rice ", mood=Mood.GOOD, is_check_in=True)
    run.log("Read")
    day = run.program.day_on(START)
    assert (day.food_note, day.mood, day.score) == ("Eggs\nand rice", Mood.GOOD, 8)
    assert day.checked_in_at is not None
    first = day.checked_in_at
    run.log(is_check_in=True)
    assert run.program.day_on(START).checked_in_at == first

    other = Run()
    other.log("Walk")
    walk = other.ids("Walk")[0]
    cleared = other.service.log_day(
        other.account,
        other.program.id,
        START,
        DayLog(marks=((walk, None),), food_note="   "),
        ZONE,
        RID,
    )
    assert cleared.program.days == ()


def test_an_explicit_no_is_a_logged_answer():
    run = Run()
    view = run.service.log_day(
        run.account,
        run.program.id,
        START,
        DayLog(marks=((run.ids("Walk")[0], False),)),
        ZONE,
        RID,
    )
    assert view.current_week.logged_days == 1
    assert view.loggable[-1].score == 4


def test_only_today_and_yesterday_can_be_logged():
    run = Run()
    run.clock.forward(2)
    run.log("Walk", day=START + timedelta(days=1))
    assert [d.local_date for d in run.view.loggable] == [
        START + timedelta(days=1),
        START + timedelta(days=2),
    ]
    for day in (START, START + timedelta(days=3), START - timedelta(days=1)):
        with pytest.raises(ProgramStateError):
            run.log("Walk", day=day)


def test_the_timezone_decides_what_today_is():
    run = Run()
    # Noon in New York is already January 3 in Auckland.
    view = run.service.get(run.account, run.program.id, "Pacific/Auckland", RID)
    assert view.today == START + timedelta(days=1)


def test_unknown_habits_and_long_notes_are_rejected():
    run = Run()
    for log in (
        DayLog(marks=((uuid4(), True),)),
        DayLog(marks=((run.ids("Walk")[0], True),) * 2),
        DayLog(food_note="x" * 501),
        DayLog(food_note="bell\x07"),
    ):
        with pytest.raises(ProgramValidationError):
            run.service.log_day(run.account, run.program.id, START, log, ZONE, RID)
    assert run.store.programs[run.program.id].days == ()


# ------------------------------------------------------------------ weeks


def play(run, days, *done):
    for _ in range(days):
        run.log(*done)
        run.clock.forward()


def test_a_week_is_complete_with_six_days_logged_and_an_average_of_seven():
    run = Run()
    play(run, 6, *ALL)
    assert run.week(1).result is WeekResult.IN_PROGRESS
    run.clock.forward()
    week = run.week(1)
    assert week.result is WeekResult.COMPLETED
    assert (week.logged_days, week.required_days) == (6, 6)
    assert week.average_score == Decimal("10.0")
    assert week.days[6].state is DayState.MISSED


def test_five_logged_days_or_a_low_average_do_not_complete_a_week():
    run = Run()
    play(run, 5, *ALL)
    run.clock.forward(2)
    assert run.week(1).result is WeekResult.NOT_COMPLETED

    low = Run()
    play(low, 7, "Sleep on time", "Walk")  # 9 on the weekend, 5 on the five workdays
    week = low.week(1)
    assert week.average_score == Decimal("6.1")
    assert week.result is WeekResult.NOT_COMPLETED


def test_logging_yesterday_can_still_complete_last_week():
    run = Run()
    play(run, 5, *ALL)
    run.clock.forward(2)
    assert run.week(1).result is WeekResult.NOT_COMPLETED
    run.log(*ALL, day=run.clock.day - timedelta(days=1))
    assert run.week(1).result is WeekResult.COMPLETED


def test_habit_rates_count_rest_days_and_leave_today_open():
    run = Run()
    play(run, 3, "Sleep on time", "Walk", "Read")
    run.log("Walk")
    week = run.week(1)
    rates = {
        rate.name: (rate.done, rate.rest_days, rate.out_of) for rate in week.habits
    }
    # Saturday and Sunday are rest days, Monday was missed, today does not count yet.
    assert rates["Workout"] == (2, 2, 3)
    assert rates["Walk"] == (4, 0, 4)
    assert rates["Read"] == (3, 0, 3)


def test_insight_names_the_weakest_habit_or_says_there_is_nothing_to_fix():
    run = Run()
    assert run.week(1).insight.code == "not_enough_data"
    play(run, 7, "Sleep on time", "Workout", "Walk")
    insight = run.week(1).insight
    assert (insight.code, insight.done, insight.out_of) == ("habit_behind", 0, 7)
    assert insight.habit_id == run.ids("Read")[0]
    good = Run()
    play(good, 7, *ALL)
    assert good.week(1).insight.code == "on_track"


# ------------------------------------------------------------------ pause


def test_paused_days_do_not_count_and_cannot_be_logged():
    run = Run()
    play(run, 3, *ALL)
    run.act("pause")
    assert run.view.status is ProgramStatus.PAUSED
    # Yesterday was not paused, so it can still be filled in; today cannot.
    assert [d.local_date for d in run.view.loggable] == [START + timedelta(days=2)]
    with pytest.raises(ProgramStateError):
        run.log("Walk")
    with pytest.raises(ProgramStateError):
        run.act("pause")
    run.clock.forward(2)
    run.act("resume")
    assert run.view.status is ProgramStatus.ACTIVE
    play(run, 2, *ALL)
    week = run.week(1)
    assert [day.state for day in week.days].count(DayState.PAUSED) == 2
    assert (week.logged_days, week.required_days) == (5, 4)
    assert week.result is WeekResult.COMPLETED


def test_a_whole_paused_week_is_paused_not_failed():
    run = Run()
    run.act("pause")
    run.clock.forward(7)
    assert run.week(1).result is WeekResult.PAUSED


def test_resuming_the_same_day_leaves_no_pause_behind():
    run = Run()
    run.log("Walk")
    run.act("pause")
    assert run.view.current_week.logged_days == 0
    run.act("resume")
    assert run.program.pauses == ()
    assert run.view.current_week.logged_days == 1
    with pytest.raises(ProgramStateError):
        run.act("resume")


# ------------------------------------------------------------------ edit


def test_editing_never_rewrites_earlier_days():
    run = Run()
    run.log("Walk", "Read")
    assert run.program.day_on(START).score == 8
    run.clock.forward()
    run.log("Read")
    run.edit(
        run.kept("Sleep on time", points=1),
        run.kept("Read", points=7),
        HabitEdit(None, habit("Water", 2, kind=HabitKind.WATER)),
        name="Reset two",
        check_in_time=time(20, 0),
    )
    program = run.service.get(run.account, run.program.id, ZONE, RID).program
    assert program.day_on(START).score == 8
    # Today follows the edit and keeps what was already done.
    today = program.day_on(run.clock.day)
    assert today.score == 7
    assert len(today.entries) == 3
    assert (program.name, program.check_in_time) == ("Reset two", time(20, 0))
    # The removed habit still shows in the week it was part of.
    assert "Walk" in [rate.name for rate in run.week(1).habits]
    assert "Walk" not in [rate.name for rate in run.week(2).habits]


def test_edit_rejects_stale_versions_foreign_habits_and_wrong_totals():
    run = Run()
    stale = run.program.version
    run.edit(run.kept("Read", points=10))
    with pytest.raises(ProgramConflictError):
        run.service.edit(
            run.account,
            run.program.id,
            stale,
            ProgramEdit("Reset", None, (run.kept("Read"),)),
            ZONE,
            RID,
        )
    with pytest.raises(ProgramValidationError):
        run.edit(HabitEdit(uuid4(), habit("Foreign", 10)))
    with pytest.raises(ProgramValidationError):
        run.edit(run.kept("Read", points=5), run.kept("Read", points=5))
    with pytest.raises(ProgramValidationError):
        run.edit(run.kept("Read", points=9))


def test_removing_the_only_thing_logged_today_unlogs_today():
    run = Run()
    run.log("Read")
    run.edit(run.kept("Walk", points=10))
    stored = run.store.programs[run.program.id]
    assert stored.days == ()


# ------------------------------------------------------------------ end, finish, delete


def test_ending_keeps_history_and_allows_a_new_program():
    run = Run()
    play(run, 2, *ALL)
    run.act("end")
    assert run.view.status is ProgramStatus.ENDED
    with pytest.raises(ProgramStateError):
        run.log("Walk")
    with pytest.raises(ProgramStateError):
        run.act("pause")
    overview = run.service.overview(run.account, ZONE, RID)
    assert overview.current is None
    assert overview.past[0].average_score == Decimal("10")
    run.service.create(
        run.account, intent(start_date=run.clock.day), ZONE, "key-2", RID
    )


def test_a_finished_program_stays_for_a_week_then_becomes_past():
    run = Run()
    run.clock.forward(14)
    overview = run.service.overview(run.account, ZONE, RID)
    assert overview.current.status is ProgramStatus.FINISHED
    # The last day can still be filled in the next day.
    assert [d.local_date for d in overview.current.loggable] == [run.program.end_date]
    run.log("Walk", day=run.program.end_date)
    with pytest.raises(ProgramStateError):
        run.act("end")
    run.clock.forward(7)
    overview = run.service.overview(run.account, ZONE, RID)
    assert overview.current is None
    assert overview.past[0].status is ProgramStatus.FINISHED


def test_starting_again_closes_the_finished_program():
    run = Run()
    run.clock.forward(14)
    run.service.create(
        run.account, intent(start_date=run.clock.day), ZONE, "key-2", RID
    )
    overview = run.service.overview(run.account, ZONE, RID)
    assert overview.current.status is ProgramStatus.ACTIVE
    assert [item.program.id for item in overview.past] == [run.program.id]


def test_upcoming_programs_wait_for_their_start():
    run = Run(start_date=START + timedelta(days=3))
    assert run.view.status is ProgramStatus.UPCOMING
    assert run.view.loggable == ()
    assert run.view.current_week.number == 1
    with pytest.raises(ProgramStateError):
        run.log("Walk")


def test_delete_removes_everything_and_other_accounts_see_nothing():
    run = Run()
    stranger = uuid4()
    with pytest.raises(ProgramNotFoundError):
        run.service.get(stranger, run.program.id, ZONE, RID)
    with pytest.raises(ProgramNotFoundError):
        run.service.delete(stranger, run.program.id, RID)
    with pytest.raises(ProgramNotFoundError):
        run.service.log_day(stranger, run.program.id, START, DayLog(), ZONE, RID)
    run.service.delete(run.account, run.program.id, RID)
    assert run.store.programs == {}
    with pytest.raises(ProgramNotFoundError):
        run.service.delete(run.account, run.program.id, RID)


def test_failed_commit_keeps_the_old_state():
    run = Run()
    run.store.fail_commit = True
    with pytest.raises(Exception):
        run.log("Walk")
    assert run.store.programs[run.program.id].days == ()
