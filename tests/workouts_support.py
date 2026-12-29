"""In-memory Workout storage for tests; never selected by runtime composition."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from app.application.workouts import WorkoutService
from app.domain.workouts import (
    Area,
    Exercise,
    Experience,
    Goal,
    Measure,
    PlanExercise,
    PlanIntent,
    PlanSessionIntent,
    PlanSource,
    WeightUnit,
    WorkoutEntry,
    WorkoutIntent,
    WorkoutSet,
    WorkoutUnavailableError,
)

MONDAY = date(2027, 1, 18)
ZONE = "America/New_York"
RID = "workout-test"

BENCH = Exercise("bench_press", "Bench press", Measure.LOAD_REPS, Area.CHEST)
SQUAT = Exercise("squat", "Squat", Measure.LOAD_REPS, Area.LEGS)
PUSH_UP = Exercise("push_up", "Push-up", Measure.REPS, Area.CHEST)
WALK = Exercise("brisk_walk", "Brisk walk", Measure.MINUTES, Area.CARDIO)
STEPS = Exercise("walk_steps", "Walk", Measure.STEPS, Area.CARDIO)


class Clock:
    """Noon in New York on a chosen date."""

    def __init__(self, day=MONDAY):
        self.day, self.minutes = day, 0

    def __call__(self):
        return datetime(
            self.day.year, self.day.month, self.day.day, 17, tzinfo=UTC
        ) + timedelta(minutes=self.minutes)

    def forward(self, days=1):
        self.day += timedelta(days=days)


class Store:
    def __init__(self):
        self.plans, self.workouts = {}, {}
        self.choices, self.rest_notes, self.targets = {}, {}, {}
        self.setups = {}
        self.fail_commit = False


class Repository:
    def __init__(self, store):
        self.store = store

    def lock_account(self, account_id):
        pass

    def plan(self, account_id):
        return self.store.plans.get(account_id)

    def _unlink(self, plan, kept):
        """What ON DELETE SET NULL does in the real tables."""
        gone = {session.id for session in plan.sessions} - kept
        for key, workout in self.store.workouts.items():
            if workout.plan_session_id in gone:
                self.store.workouts[key] = replace(workout, plan_session_id=None)
        for key, choice in self.store.choices.items():
            if choice.plan_session_id in gone:
                self.store.choices[key] = replace(choice, plan_session_id=None)
        for key, setup in self.store.setups.items():
            if setup.plan_session_id in gone:
                self.store.setups[key] = replace(setup, plan_session_id=None)

    def save_plan(self, plan):
        current = self.store.plans.get(plan.user_account_id)
        if current:
            self._unlink(current, {session.id for session in plan.sessions})
        self.store.plans[plan.user_account_id] = plan

    def delete_plan(self, account_id):
        plan = self.store.plans.pop(account_id, None)
        if plan:
            self._unlink(plan, set())

    def workout(self, account_id, workout_id):
        found = self.store.workouts.get(workout_id)
        return found if found and found.user_account_id == account_id else None

    def is_id_taken(self, workout_id):
        return workout_id in self.store.workouts

    def _owned(self, account_id):
        return [
            item
            for item in self.store.workouts.values()
            if item.user_account_id == account_id
        ]

    def count_on(self, account_id, day):
        return sum(item.local_date == day for item in self._owned(account_id))

    def workouts(self, account_id, limit, before=None):
        found = [
            item
            for item in self._owned(account_id)
            if before is None or (item.finished_at, item.id) < before
        ]
        return sorted(
            found, key=lambda item: (item.finished_at, item.id), reverse=True
        )[:limit]

    def save_workout(self, workout):
        self.store.workouts[workout.id] = workout

    def delete_workout(self, account_id, workout_id):
        if self.workout(account_id, workout_id) is None:
            return False
        del self.store.workouts[workout_id]
        return True

    def _since(self, items, account_id, since):
        return [
            item
            for (owner, day), item in sorted(items.items(), key=lambda pair: pair[0][1])
            if owner == account_id and day >= since
        ]

    def choices(self, account_id, since):
        return self._since(self.store.choices, account_id, since)

    def save_choice(self, account_id, choice):
        self.store.choices[account_id, choice.local_date] = choice

    def delete_choice(self, account_id, day):
        self.store.choices.pop((account_id, day), None)

    def rest_notes(self, account_id, since):
        return self._since(self.store.rest_notes, account_id, since)

    def save_rest_note(self, account_id, note):
        self.store.rest_notes[account_id, note.local_date] = note

    def delete_rest_note(self, account_id, day):
        self.store.rest_notes.pop((account_id, day), None)

    def day_setups(self, account_id, since):
        return self._since(self.store.setups, account_id, since)

    def save_day_setup(self, account_id, setup):
        self.store.setups[account_id, setup.local_date] = setup

    def delete_day_setup(self, account_id, day):
        self.store.setups.pop((account_id, day), None)

    def next_targets(self, account_id):
        return [
            item
            for (owner, _), item in sorted(
                self.store.targets.items(), key=lambda pair: pair[0][1]
            )
            if owner == account_id
        ]

    def save_next_target(self, account_id, target):
        self.store.targets[account_id, target.exercise_key] = target

    def delete_next_target(self, account_id, key):
        self.store.targets.pop((account_id, key), None)


class Unit:
    def __init__(self, store):
        self.store = store
        self.workouts = Repository(store)
        self.committed = False

    def __enter__(self):
        self.before = deepcopy(self.store.__dict__)
        return self

    def __exit__(self, *_):
        if not self.committed:
            self.store.__dict__.update(self.before)

    def commit(self):
        if self.store.fail_commit:
            raise WorkoutUnavailableError("Commit failed")
        self.committed = True


def planned(exercise, sets=3, target=12, start=None):
    return PlanExercise(exercise, sets, target, start)


def session(name, *exercises, id=None):
    return PlanSessionIntent(id, name, exercises)


def plan_intent(**changes):
    return replace(
        PlanIntent(
            source=PlanSource.COACH,
            weight_unit=WeightUnit.KILOGRAMS,
            weekdays=(1, 3, 5),
            sessions=(
                session("Upper body", planned(BENCH, start=40_000), planned(PUSH_UP)),
                session("Legs", planned(SQUAT, target=10, start=50_000)),
            ),
            goal=Goal.BUILD_MUSCLE,
            experience=Experience.SOME,
        ),
        **changes,
    )


def done(*amounts, load=None, distance=None):
    return tuple(
        WorkoutSet(
            amount,
            None if amount is None else load,
            None if amount is None else distance,
        )
        for amount in amounts
    )


def entry(exercise=BENCH, *, sets=None, **changes):
    has_load = exercise.measure is Measure.LOAD_REPS
    return replace(
        WorkoutEntry(
            exercise=exercise,
            planned_set_count=3,
            target_amount=12,
            goal_amount=12,
            sets=(
                done(12, 12, 12, load=40_000 if has_load else None)
                if sets is None
                else sets
            ),
            target_load_grams=40_000 if has_load else None,
        ),
        **changes,
    )


def workout_intent(day=MONDAY, *entries, **changes):
    start = datetime(day.year, day.month, day.day, 22, tzinfo=UTC)
    return replace(
        WorkoutIntent(
            name="Upper body",
            local_date=day,
            started_at=start,
            finished_at=start + timedelta(minutes=35),
            entries=entries or (entry(),),
        ),
        **changes,
    )


def fixture(day=MONDAY):
    store, clock = Store(), Clock(day)
    return uuid4(), store, clock, WorkoutService(lambda _: Unit(store), clock=clock)
