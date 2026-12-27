"""Programs: plans a person follows day by day. Pure rules, no framework or storage.

A program is a whole number of weeks. Each habit is worth points and all habits together are
worth 10 a day. A day counts once something was recorded for it. The habits and points of a
recorded day are kept with that day, so changing the program later never rewrites history.
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
import unicodedata
from uuid import UUID

DAILY_POINTS = 10
MAX_HABITS = 10
MAX_WEEKS = 26
MAX_START_AHEAD_DAYS = 90
FINISHED_VISIBLE_DAYS = 7
GOAL_AVERAGE = Decimal(7)
ALL_WEEKDAYS = (1, 2, 3, 4, 5, 6, 7)


class ProgramError(RuntimeError):
    pass


class ProgramValidationError(ProgramError):
    pass


class ProgramNotFoundError(ProgramError):
    pass


class ProgramConflictError(ProgramError):
    """The program changed since the caller read it."""


class ProgramStateError(ProgramError):
    """The program cannot do this now, for example logging while paused."""


class ProgramAlreadyActiveError(ProgramError):
    pass


class ProgramIdempotencyConflictError(ProgramError):
    pass


class ProgramUnavailableError(ProgramError):
    pass


class ProgramsDisabledError(ProgramError):
    """The off switch: Programs is not turned on for this server."""


class HabitKind(StrEnum):
    SLEEP = "sleep"
    WORKOUT = "workout"
    FOOD = "food"
    WALK = "walk"
    READ = "read"
    CALM = "calm"
    PHONE = "phone"
    WATER = "water"
    OTHER = "other"


class TargetKind(StrEnum):
    AMOUNT = "amount"
    TIME = "time"
    NONE = "none"


class HabitUnit(StrEnum):
    MINUTES = "min"
    HOURS = "hours"
    PAGES = "pages"
    GRAMS = "g"
    GLASSES = "glasses"
    STEPS = "steps"
    TIMES = "times"


class TemplateCode(StrEnum):
    FITNESS_RESET = "fitness_reset"
    BETTER_SLEEP = "better_sleep"
    READING_HABIT = "reading_habit"
    BLANK = "blank"


class Mood(StrEnum):
    GOOD = "good"
    OKAY = "okay"
    LOW = "low"


class ProgramStatus(StrEnum):
    UPCOMING = "upcoming"
    ACTIVE = "active"
    PAUSED = "paused"
    FINISHED = "finished"
    ENDED = "ended"


class DayState(StrEnum):
    LOGGED = "logged"
    MISSED = "missed"
    TODAY = "today"
    UPCOMING = "upcoming"
    PAUSED = "paused"
    ENDED = "ended"


class WeekResult(StrEnum):
    UPCOMING = "upcoming"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    NOT_COMPLETED = "not_completed"
    PAUSED = "paused"
    ENDED = "ended"


def clean_text(value: object, limit: int, *, allow_newlines: bool = False) -> str:
    if not isinstance(value, str):
        raise ProgramValidationError("Invalid text")
    text = value.strip()
    if not text or len(text) > limit:
        raise ProgramValidationError("Invalid text")
    for character in text:
        if unicodedata.category(character) == "Cc" and not (
            allow_newlines and character == "\n"
        ):
            raise ProgramValidationError("Invalid text")
    return text


def clean_time(value: object) -> time | None:
    if value is None:
        return None
    if type(value) is not time or value.tzinfo or value.second or value.microsecond:
        raise ProgramValidationError("Invalid time")
    return value


@dataclass(frozen=True, slots=True)
class HabitTarget:
    from_week: int
    amount: int | None = None
    at: time | None = None


@dataclass(frozen=True, slots=True)
class HabitIntent:
    name: str
    kind: HabitKind
    target_kind: TargetKind
    points: int
    unit: HabitUnit | None = None
    targets: tuple[HabitTarget, ...] = ()
    weekdays: tuple[int, ...] = ALL_WEEKDAYS
    reminder_time: time | None = None

    def normalized(self, length_weeks: int) -> "HabitIntent":
        name = clean_text(self.name, 40)
        if type(self.points) is not int or not 1 <= self.points <= DAILY_POINTS:
            raise ProgramValidationError("Invalid points")
        weekdays = tuple(sorted(set(self.weekdays)))
        if not weekdays or not set(weekdays) <= set(ALL_WEEKDAYS):
            raise ProgramValidationError("Invalid weekdays")
        targets = tuple(sorted(self.targets, key=lambda target: target.from_week))
        weeks = [target.from_week for target in targets]
        if self.target_kind is TargetKind.NONE:
            if targets or self.unit is not None:
                raise ProgramValidationError("Invalid target")
        else:
            if (
                not targets
                or weeks[0] != 1
                or len(set(weeks)) != len(weeks)
                or any(type(w) is not int or w > length_weeks for w in weeks)
            ):
                raise ProgramValidationError("Invalid target weeks")
            if self.target_kind is TargetKind.AMOUNT:
                if self.unit is None or any(
                    type(t.amount) is not int
                    or not 1 <= t.amount <= 100_000
                    or t.at is not None
                    for t in targets
                ):
                    raise ProgramValidationError("Invalid target amount")
            elif self.unit is not None or any(
                t.amount is not None or clean_time(t.at) is None for t in targets
            ):
                raise ProgramValidationError("Invalid target time")
        return replace(
            self,
            name=name,
            kind=HabitKind(self.kind),
            targets=targets,
            weekdays=weekdays,
            reminder_time=clean_time(self.reminder_time),
        )

    def target_in_week(self, week: int) -> HabitTarget | None:
        current = None
        for target in self.targets:
            if target.from_week <= week:
                current = target
        return current


@dataclass(frozen=True, slots=True)
class Habit:
    id: UUID
    intent: HabitIntent
    position: int
    is_removed: bool = False

    def is_rest_day(self, day: date) -> bool:
        return day.isoweekday() not in self.intent.weekdays


@dataclass(frozen=True, slots=True)
class Pause:
    id: UUID
    start_date: date
    end_date: date | None = None

    def covers(self, day: date) -> bool:
        return self.start_date <= day and (
            self.end_date is None or day <= self.end_date
        )


@dataclass(frozen=True, slots=True)
class DayEntry:
    habit_id: UUID
    points: int
    is_rest_day: bool
    is_done: bool | None = None

    @property
    def earned(self) -> bool:
        return self.is_rest_day or self.is_done is True


@dataclass(frozen=True, slots=True)
class ProgramDay:
    local_date: date
    entries: tuple[DayEntry, ...]
    food_note: str | None = None
    mood: Mood | None = None
    checked_in_at: datetime | None = None

    @property
    def score(self) -> int:
        return sum(entry.points for entry in self.entries if entry.earned)

    @property
    def is_empty(self) -> bool:
        return (
            all(entry.is_done is None for entry in self.entries)
            and self.food_note is None
            and self.mood is None
            and self.checked_in_at is None
        )


@dataclass(frozen=True, slots=True)
class ProgramIntent:
    name: str
    template_code: TemplateCode
    start_date: date
    length_weeks: int
    check_in_time: time | None
    habits: tuple[HabitIntent, ...]

    def normalized(self) -> "ProgramIntent":
        if (
            type(self.length_weeks) is not int
            or not 1 <= self.length_weeks <= MAX_WEEKS
        ):
            raise ProgramValidationError("Invalid length")
        if type(self.start_date) is not date:
            raise ProgramValidationError("Invalid start")
        return replace(
            self,
            name=clean_text(self.name, 60),
            template_code=TemplateCode(self.template_code),
            check_in_time=clean_time(self.check_in_time),
            habits=normalized_habits(self.habits, self.length_weeks),
        )


def normalized_habits(
    habits: tuple[HabitIntent, ...], length_weeks: int
) -> tuple[HabitIntent, ...]:
    if not 1 <= len(habits) <= MAX_HABITS:
        raise ProgramValidationError("Invalid habit count")
    result = tuple(habit.normalized(length_weeks) for habit in habits)
    if sum(habit.points for habit in result) != DAILY_POINTS:
        raise ProgramValidationError("Habits must add up to 10 points")
    return result


@dataclass(frozen=True, slots=True)
class Program:
    id: UUID
    user_account_id: UUID
    name: str
    template_code: TemplateCode
    start_date: date
    length_weeks: int
    check_in_time: time | None
    ended_on: date | None
    is_closed: bool
    habits: tuple[Habit, ...]
    pauses: tuple[Pause, ...]
    created_at: datetime
    updated_at: datetime
    version: int
    days: tuple[ProgramDay, ...] = field(default=())

    @property
    def end_date(self) -> date:
        return self.start_date + timedelta(days=self.length_weeks * 7 - 1)

    @property
    def active_habits(self) -> tuple[Habit, ...]:
        return tuple(habit for habit in self.habits if not habit.is_removed)

    def is_paused_on(self, day: date) -> bool:
        return any(pause.covers(day) for pause in self.pauses)

    def status_on(self, today: date) -> ProgramStatus:
        if self.ended_on is not None:
            return ProgramStatus.ENDED
        if today > self.end_date:
            return ProgramStatus.FINISHED
        if today < self.start_date:
            return ProgramStatus.UPCOMING
        return (
            ProgramStatus.PAUSED if self.is_paused_on(today) else ProgramStatus.ACTIVE
        )

    def is_current_on(self, today: date) -> bool:
        """Current until it is closed, plus a week after its last day."""
        return not self.is_closed and today <= self.end_date + timedelta(
            days=FINISHED_VISIBLE_DAYS
        )

    def contains(self, day: date) -> bool:
        return self.start_date <= day <= self.end_date and (
            self.ended_on is None or day <= self.ended_on
        )

    def can_log(self, day: date, today: date) -> bool:
        """Today and yesterday only, inside the program, and never a paused day."""
        return (
            not self.is_closed
            and self.contains(day)
            and today - timedelta(days=1) <= day <= today
            and not self.is_paused_on(day)
        )

    def week_of(self, day: date) -> int:
        return min(max((day - self.start_date).days // 7 + 1, 1), self.length_weeks)

    def week_range(self, week: int) -> tuple[date, date]:
        start = self.start_date + timedelta(days=(week - 1) * 7)
        return start, start + timedelta(days=6)

    def day_on(self, day: date) -> ProgramDay | None:
        return next((item for item in self.days if item.local_date == day), None)

    def blank_day(self, day: date) -> ProgramDay:
        return ProgramDay(
            day,
            tuple(
                DayEntry(habit.id, habit.intent.points, habit.is_rest_day(day))
                for habit in self.active_habits
            ),
        )

    def resnapshot(self, day: ProgramDay) -> ProgramDay:
        """After an edit, the day follows the new habits and keeps what was already done."""
        done = {entry.habit_id: entry.is_done for entry in day.entries}
        blank = self.blank_day(day.local_date)
        return replace(
            day,
            entries=tuple(
                replace(entry, is_done=done.get(entry.habit_id))
                for entry in blank.entries
            ),
        )


@dataclass(frozen=True, slots=True)
class WeekDay:
    local_date: date
    state: DayState
    score: int | None


@dataclass(frozen=True, slots=True)
class HabitRate:
    habit_id: UUID
    name: str
    kind: HabitKind
    done: int
    rest_days: int
    out_of: int


@dataclass(frozen=True, slots=True)
class WeekInsight:
    """The one thing to fix. Codes only: the app owns the words."""

    code: str
    habit_id: UUID | None = None
    done: int | None = None
    out_of: int | None = None


@dataclass(frozen=True, slots=True)
class WeekSummary:
    number: int
    start_date: date
    end_date: date
    result: WeekResult
    average_score: Decimal | None
    logged_days: int
    required_days: int
    days: tuple[WeekDay, ...]
    habits: tuple[HabitRate, ...]
    insight: WeekInsight


def _one_decimal(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def _day_state(program: Program, day: date, today: date) -> DayState:
    if program.ended_on is not None and day > program.ended_on:
        return DayState.ENDED
    if program.is_paused_on(day):
        return DayState.PAUSED
    if program.day_on(day) is not None:
        return DayState.LOGGED
    if day == today:
        return DayState.TODAY
    return DayState.UPCOMING if day > today else DayState.MISSED


def summarize_week(program: Program, number: int, today: date) -> WeekSummary:
    start, end = program.week_range(number)
    dates = [start + timedelta(days=offset) for offset in range(7)]
    states = {day: _day_state(program, day, today) for day in dates}
    logged = [program.day_on(day) for day in dates if states[day] is DayState.LOGGED]
    logged = [day for day in logged if day is not None]
    available = sum(
        state not in (DayState.PAUSED, DayState.ENDED) for state in states.values()
    )
    required = max(1, available - 1) if available else 0
    average = (
        Decimal(sum(day.score for day in logged)) / len(logged) if logged else None
    )
    if program.ended_on is not None and program.ended_on < end:
        result = WeekResult.ENDED
    elif today < start:
        result = WeekResult.UPCOMING
    elif today <= end:
        result = WeekResult.IN_PROGRESS
    elif available == 0:
        result = WeekResult.PAUSED
    elif len(logged) >= required and average is not None and average >= GOAL_AVERAGE:
        result = WeekResult.COMPLETED
    else:
        result = WeekResult.NOT_COMPLETED
    rates = _habit_rates(program, dates, states, today)
    return WeekSummary(
        number,
        start,
        end,
        result,
        None if average is None else _one_decimal(average),
        len(logged),
        required,
        tuple(
            WeekDay(
                day,
                states[day],
                (
                    None
                    if states[day] is not DayState.LOGGED
                    else next(item.score for item in logged if item.local_date == day)
                ),
            )
            for day in dates
        ),
        rates,
        _insight(rates, len(logged)),
    )


def _habit_rates(
    program: Program, dates: list[date], states: dict[date, DayState], today: date
) -> tuple[HabitRate, ...]:
    rates = []
    for habit in program.habits:
        done = rest = out_of = 0
        seen = False
        for day in dates:
            state = states[day]
            if state in (DayState.PAUSED, DayState.ENDED, DayState.UPCOMING):
                continue
            record = program.day_on(day)
            entry = (
                None
                if record is None
                else next((e for e in record.entries if e.habit_id == habit.id), None)
            )
            seen = seen or entry is not None
            # A recorded day without this habit was before it was added or after it left.
            if record is not None and entry is None:
                continue
            earned = entry is not None and entry.earned
            # Today is not over: it only counts once the habit is done.
            if day >= today and not earned:
                continue
            out_of += 1
            done += earned
            rest += (
                entry is not None and entry.is_rest_day and entry.is_done is not True
            )
        if seen or not habit.is_removed:
            rates.append(
                HabitRate(
                    habit.id, habit.intent.name, habit.intent.kind, done, rest, out_of
                )
            )
    return tuple(rates)


def _insight(rates: tuple[HabitRate, ...], logged_days: int) -> WeekInsight:
    if logged_days < 2:
        return WeekInsight("not_enough_data")
    behind = [rate for rate in rates if rate.out_of >= 2 and rate.done < rate.out_of]
    # Lowest share first, compared without fractions; the program's own order breaks ties.
    worst = min(behind, key=lambda rate: Decimal(rate.done) / rate.out_of, default=None)
    if worst is None or worst.out_of - worst.done < 2:
        return WeekInsight("on_track")
    return WeekInsight("habit_behind", worst.habit_id, worst.done, worst.out_of)
