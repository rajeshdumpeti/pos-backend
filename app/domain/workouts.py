"""Workouts: a training plan, what was really done, and small choices about days.

The server keeps facts and protects them. It never invents a value: a set that was not done has
no amount, and a day without a workout is unknown, not failed. The coach's next step and the
turn of each planned session are worked out from these facts in the app, so they also work
without a signal in the gym.
"""

import base64
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from hashlib import sha256
import json
import re
import unicodedata
from uuid import UUID

from app.domain.planning import PlanValidationError, utc

MAX_SESSIONS = 7
MAX_PLAN_EXERCISES = 15
MAX_PLAN_SETS = 10
MAX_ENTRIES = 30
MAX_SETS = 20
MAX_WORKOUTS_A_DAY = 10
MAX_NEXT_TARGETS = 200
MAX_LOAD_GRAMS = 500_000
MAX_DISTANCE_METERS = 300_000
NOTE_LIMIT = 300
# A phone can be without a signal for a long time. What was done must still be accepted.
MAX_BACKDATE_DAYS = 366
CHOICE_WINDOW_DAYS = 30
# A day can be prepared one week ahead.
SETUP_WINDOW_DAYS = 7
ALL_WEEKDAYS = (1, 2, 3, 4, 5, 6, 7)

_EXERCISE_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")


class WorkoutError(RuntimeError):
    pass


class WorkoutValidationError(WorkoutError):
    pass


class WorkoutNotFoundError(WorkoutError):
    pass


class WorkoutPlanNotFoundError(WorkoutError):
    pass


class WorkoutConflictError(WorkoutError):
    """The plan or workout changed since the caller read it."""


class WorkoutLimitError(WorkoutError):
    """The day already has as many workouts as POS keeps."""


class WorkoutUnavailableError(WorkoutError):
    pass


class WorkoutDisabledError(WorkoutError):
    """The off switch: Workout is not turned on for this server."""


class Measure(StrEnum):
    """What one set is counted in. A load only exists with ``load_reps``."""

    LOAD_REPS = "load_reps"
    REPS = "reps"
    SECONDS = "seconds"
    MINUTES = "minutes"
    STEPS = "steps"


class Area(StrEnum):
    CHEST = "chest"
    BACK = "back"
    SHOULDERS = "shoulders"
    LEGS = "legs"
    ARMS = "arms"
    CORE = "core"
    CARDIO = "cardio"
    OTHER = "other"


class PlanSource(StrEnum):
    COACH = "coach"
    OWN = "own"


class Goal(StrEnum):
    BUILD_MUSCLE = "build_muscle"
    GET_STRONGER = "get_stronger"
    LOSE_WEIGHT = "lose_weight"
    STAY_HEALTHY = "stay_healthy"


class Experience(StrEnum):
    NEW = "new"
    SOME = "some"
    REGULAR = "regular"


class WeightUnit(StrEnum):
    KILOGRAMS = "kg"
    POUNDS = "lb"


class DayChoiceKind(StrEnum):
    ADDED = "added"
    MOVED = "moved"
    SKIPPED = "skipped"


class SetupChange(StrEnum):
    """``added``: not in the session. ``changed``: other numbers for one that is.
    ``left_out``: not on this day."""

    ADDED = "added"
    CHANGED = "changed"
    LEFT_OUT = "left_out"


class RestFeeling(StrEnum):
    FRESH = "fresh"
    A_BIT_SORE = "a_bit_sore"
    VERY_SORE = "very_sore"


AMOUNT_LIMITS = {
    Measure.LOAD_REPS: 1_000,
    Measure.REPS: 1_000,
    Measure.SECONDS: 3_600,
    Measure.MINUTES: 1_440,
    Measure.STEPS: 30_000,
}


def clean_text(value: object, limit: int, *, allow_newlines: bool = False) -> str:
    if not isinstance(value, str):
        raise WorkoutValidationError("Invalid text")
    text = value.strip()
    if not text or len(text) > limit:
        raise WorkoutValidationError("Invalid text")
    for character in text:
        if unicodedata.category(character) == "Cc" and not (
            allow_newlines and character == "\n"
        ):
            raise WorkoutValidationError("Invalid text")
    return text


def clean_note(value: str | None) -> str | None:
    """An empty note is no note."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return clean_text(value, NOTE_LIMIT, allow_newlines=True)


def whole(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise WorkoutValidationError("Invalid number")
    return value


def _instant(value: datetime) -> datetime:
    try:
        return utc(value)
    except PlanValidationError:
        raise WorkoutValidationError("An offset is required") from None


@dataclass(frozen=True, slots=True)
class Exercise:
    """The name travels with every record, so history reads the same after the app's list changes."""

    key: str
    name: str
    measure: Measure
    area: Area

    def normalized(self) -> "Exercise":
        if not isinstance(self.key, str) or not _EXERCISE_KEY.fullmatch(self.key):
            raise WorkoutValidationError("Invalid exercise")
        return Exercise(
            self.key, clean_text(self.name, 60), Measure(self.measure), Area(self.area)
        )

    def amount(self, value: object) -> int:
        return whole(value, 1, AMOUNT_LIMITS[self.measure])

    def load(self, value: int | None) -> int | None:
        if value is None:
            return None
        if self.measure is not Measure.LOAD_REPS:
            raise WorkoutValidationError("This exercise has no load")
        return whole(value, 0, MAX_LOAD_GRAMS)


# ----------------------------------------------------------------------------- plan


@dataclass(frozen=True, slots=True)
class PlanExercise:
    exercise: Exercise
    set_count: int
    target_amount: int
    start_load_grams: int | None = None

    def normalized(self) -> "PlanExercise":
        exercise = self.exercise.normalized()
        return PlanExercise(
            exercise,
            whole(self.set_count, 1, MAX_PLAN_SETS),
            exercise.amount(self.target_amount),
            exercise.load(self.start_load_grams),
        )


@dataclass(frozen=True, slots=True)
class PlanSessionIntent:
    """One planned workout. Without an ID it is new."""

    id: UUID | None
    name: str
    exercises: tuple[PlanExercise, ...]

    def normalized(self) -> "PlanSessionIntent":
        if not 1 <= len(self.exercises) <= MAX_PLAN_EXERCISES:
            raise WorkoutValidationError("Invalid exercise count")
        exercises = tuple(item.normalized() for item in self.exercises)
        keys = [item.exercise.key for item in exercises]
        if len(set(keys)) != len(keys):
            raise WorkoutValidationError("An exercise is listed twice")
        return PlanSessionIntent(self.id, clean_text(self.name, 40), exercises)


@dataclass(frozen=True, slots=True)
class PlanIntent:
    source: PlanSource
    weight_unit: WeightUnit
    weekdays: tuple[int, ...]
    sessions: tuple[PlanSessionIntent, ...]
    goal: Goal | None = None
    experience: Experience | None = None

    def normalized(self) -> "PlanIntent":
        weekdays = tuple(sorted(set(self.weekdays)))
        if not weekdays or not set(weekdays) <= set(ALL_WEEKDAYS):
            raise WorkoutValidationError("Invalid weekdays")
        if not 1 <= len(self.sessions) <= MAX_SESSIONS:
            raise WorkoutValidationError("Invalid session count")
        sessions = tuple(session.normalized() for session in self.sessions)
        known = [session.id for session in sessions if session.id is not None]
        if len(set(known)) != len(known):
            raise WorkoutValidationError("A session is listed twice")
        return replace(self, weekdays=weekdays, sessions=sessions)


@dataclass(frozen=True, slots=True)
class PlanSession:
    id: UUID
    name: str
    exercises: tuple[PlanExercise, ...]


@dataclass(frozen=True, slots=True)
class Schedule:
    """The training days from one date on. Earlier weeks keep the days they had."""

    from_date: date
    weekdays: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class WorkoutPlan:
    id: UUID
    user_account_id: UUID
    source: PlanSource
    goal: Goal | None
    experience: Experience | None
    weight_unit: WeightUnit
    sessions: tuple[PlanSession, ...]
    schedules: tuple[Schedule, ...]
    # Turns taken before this moment belong to an older plan.
    rotation_from: datetime
    created_at: datetime
    updated_at: datetime
    version: int

    @property
    def weekdays(self) -> tuple[int, ...]:
        return self.schedules[-1].weekdays

    def matches(self, intent: PlanIntent) -> bool:
        """The same content, whatever the IDs. A repeated save is then not a conflict."""
        return (
            self.source,
            self.goal,
            self.experience,
            self.weight_unit,
            self.weekdays,
            tuple((session.name, session.exercises) for session in self.sessions),
        ) == (
            intent.source,
            intent.goal,
            intent.experience,
            intent.weight_unit,
            intent.weekdays,
            tuple((session.name, session.exercises) for session in intent.sessions),
        )

    def position_of(self, session_id: UUID) -> int | None:
        return next(
            (
                position
                for position, session in enumerate(self.sessions)
                if session.id == session_id
            ),
            None,
        )


# ----------------------------------------------------------------------------- workouts


@dataclass(frozen=True, slots=True)
class WorkoutSet:
    """``amount`` is empty when the set was not done. That is unknown, never zero."""

    amount: int | None = None
    load_grams: int | None = None
    distance_meters: int | None = None


@dataclass(frozen=True, slots=True)
class WorkoutEntry:
    """One exercise: what was planned, and apart from it, what was done."""

    exercise: Exercise
    planned_set_count: int
    target_amount: int
    goal_amount: int
    sets: tuple[WorkoutSet, ...]
    target_load_grams: int | None = None
    is_skipped: bool = False
    # The planned exercise when another one was done instead.
    replaces_key: str | None = None
    replaces_name: str | None = None

    def normalized(self) -> "WorkoutEntry":
        exercise = self.exercise.normalized()
        if not 0 <= len(self.sets) <= MAX_SETS:
            raise WorkoutValidationError("Invalid set count")
        sets = []
        for item in self.sets:
            load = exercise.load(item.load_grams)
            distance = item.distance_meters
            if distance is not None:
                if exercise.measure is not Measure.MINUTES:
                    raise WorkoutValidationError("This exercise has no distance")
                whole(distance, 1, MAX_DISTANCE_METERS)
            if item.amount is None:
                if load is not None or distance is not None:
                    raise WorkoutValidationError(
                        "A set that was not done has no values"
                    )
            else:
                exercise.amount(item.amount)
            sets.append(WorkoutSet(item.amount, load, distance))
        if (self.replaces_key is None) != (self.replaces_name is None):
            raise WorkoutValidationError("Invalid substitution")
        if self.replaces_key is not None and not _EXERCISE_KEY.fullmatch(
            self.replaces_key
        ):
            raise WorkoutValidationError("Invalid substitution")
        return replace(
            self,
            exercise=exercise,
            planned_set_count=whole(self.planned_set_count, 0, MAX_SETS),
            target_amount=exercise.amount(self.target_amount),
            goal_amount=exercise.amount(self.goal_amount),
            target_load_grams=exercise.load(self.target_load_grams),
            sets=tuple(sets),
            replaces_name=(
                None
                if self.replaces_name is None
                else clean_text(self.replaces_name, 60)
            ),
        )

    @property
    def is_done(self) -> bool:
        return any(item.amount is not None for item in self.sets)


@dataclass(frozen=True, slots=True)
class WorkoutIntent:
    name: str
    local_date: date
    started_at: datetime
    finished_at: datetime
    entries: tuple[WorkoutEntry, ...]
    note: str | None = None
    plan_session_id: UUID | None = None
    takes_plan_turn: bool = False

    def normalized(self) -> "WorkoutIntent":
        started, finished = _instant(self.started_at), _instant(self.finished_at)
        if not timedelta(0) <= finished - started <= timedelta(hours=24):
            raise WorkoutValidationError("Invalid workout times")
        if type(self.local_date) is not date:
            raise WorkoutValidationError("Invalid date")
        if not 1 <= len(self.entries) <= MAX_ENTRIES:
            raise WorkoutValidationError("Invalid exercise count")
        entries = tuple(entry.normalized() for entry in self.entries)
        if not any(entry.is_done for entry in entries):
            raise WorkoutValidationError("A workout needs one finished set")
        if self.takes_plan_turn and self.plan_session_id is None:
            raise WorkoutValidationError("A plan turn needs its session")
        return replace(
            self,
            name=clean_text(self.name, 40),
            started_at=started,
            finished_at=finished,
            entries=entries,
            note=clean_note(self.note),
        )


@dataclass(frozen=True, slots=True)
class Workout:
    id: UUID
    user_account_id: UUID
    name: str
    local_date: date
    started_at: datetime
    finished_at: datetime
    entries: tuple[WorkoutEntry, ...]
    note: str | None
    plan_session_id: UUID | None
    # Kept with the workout, so the turn survives a session that was removed later.
    plan_session_position: int | None
    takes_plan_turn: bool
    created_at: datetime
    updated_at: datetime
    version: int

    def matches(self, intent: WorkoutIntent) -> bool:
        return (
            self.name,
            self.local_date,
            self.started_at,
            self.finished_at,
            self.entries,
            self.note,
        ) == (
            intent.name,
            intent.local_date,
            intent.started_at,
            intent.finished_at,
            intent.entries,
            intent.note,
        )


# ----------------------------------------------------------------------------- days


@dataclass(frozen=True, slots=True)
class DayChoice:
    """``added``: train on this day too. ``moved``: not on this day, the session waits.
    ``skipped``: the session of this day is left out and the next one follows."""

    local_date: date
    kind: DayChoiceKind
    plan_session_id: UUID | None
    plan_session_position: int | None
    decided_at: datetime


@dataclass(frozen=True, slots=True)
class DayChange:
    """``kind`` empty takes the choice away again."""

    local_date: date
    kind: DayChoiceKind | None
    plan_session_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class RestNote:
    local_date: date
    feeling: RestFeeling | None
    note: str | None


@dataclass(frozen=True, slots=True)
class SetupExercise:
    """An empty load is unknown: the app shows the last one, or asks at the gym.
    ``set_amounts`` is only there when the sets differ, for example 12, 10 and 8 reps.
    """

    change: SetupChange
    exercise: Exercise
    set_count: int
    target_amount: int
    load_grams: int | None = None
    set_amounts: tuple[int, ...] | None = None

    def normalized(self) -> "SetupExercise":
        exercise = self.exercise.normalized()
        amounts = self.set_amounts
        if amounts is not None:
            if len(amounts) != self.set_count:
                raise WorkoutValidationError("Every set needs its amount")
            amounts = tuple(exercise.amount(item) for item in amounts)
        return SetupExercise(
            SetupChange(self.change),
            exercise,
            whole(self.set_count, 1, MAX_PLAN_SETS),
            exercise.amount(self.target_amount),
            exercise.load(self.load_grams),
            amounts,
        )


@dataclass(frozen=True, slots=True)
class DaySetupIntent:
    """What the person prepared for one day. It never changes the plan."""

    plan_session_id: UUID | None = None
    start_time: time | None = None
    exercises: tuple[SetupExercise, ...] = ()

    @property
    def is_empty(self) -> bool:
        return (
            self.plan_session_id is None
            and self.start_time is None
            and not self.exercises
        )

    def normalized(self) -> "DaySetupIntent":
        start = self.start_time
        if start is not None and (
            type(start) is not time
            or start.tzinfo is not None
            or start.second
            or start.microsecond
        ):
            raise WorkoutValidationError("Invalid time")
        if len(self.exercises) > MAX_ENTRIES:
            raise WorkoutValidationError("Invalid exercise count")
        exercises = tuple(item.normalized() for item in self.exercises)
        keys = [item.exercise.key for item in exercises]
        if len(set(keys)) != len(keys):
            raise WorkoutValidationError("An exercise is listed twice")
        return replace(self, exercises=exercises)


@dataclass(frozen=True, slots=True)
class DaySetup:
    """``start_time`` is the phone's own clock. ``set_at`` tells it from a later "not today"."""

    local_date: date
    plan_session_id: UUID | None
    start_time: time | None
    exercises: tuple[SetupExercise, ...]
    set_at: datetime


@dataclass(frozen=True, slots=True)
class NextTarget:
    """What the person chose for next time. A workout finished after ``set_at`` uses it up."""

    exercise_key: str
    target_amount: int
    load_grams: int | None
    set_at: datetime


def exercise_key(value: str) -> str:
    if not isinstance(value, str) or not _EXERCISE_KEY.fullmatch(value):
        raise WorkoutValidationError("Invalid exercise")
    return value


# ----------------------------------------------------------------------------- paging


def _owner(account_id: UUID) -> str:
    return sha256(f"workouts:{account_id}".encode()).hexdigest()[:16]


def cursor_encode(account_id: UUID, workout: Workout) -> str:
    value = [_owner(account_id), workout.finished_at.isoformat(), str(workout.id)]
    text = json.dumps(value, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(text).decode().rstrip("=")


def cursor_decode(value: str, account_id: UUID) -> tuple[datetime, UUID]:
    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 1024:
            raise ValueError()
        data = json.loads(
            base64.b64decode(
                value + "=" * (-len(value) % 4), altchars=b"-_", validate=True
            )
        )
        if (
            not isinstance(data, list)
            or len(data) != 3
            or data[0] != _owner(account_id)
            or not all(isinstance(item, str) for item in data)
        ):
            raise ValueError()
        return utc(datetime.fromisoformat(data[1])), UUID(data[2])
    except (ValueError, TypeError, OverflowError, UnicodeError, PlanValidationError):
        raise WorkoutValidationError("Invalid cursor") from None
