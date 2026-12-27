"""Closed HTTP contracts for Programs v1. Times of day are local wall-clock "HH:MM"."""

from datetime import date, datetime, time
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, StringConstraints, field_validator

from app.api.planning_schemas import ClosedSchema
from app.application.programs import (
    UNSET,
    DayLog,
    HabitEdit,
    PastProgram,
    ProgramEdit,
    ProgramsOverview,
    ProgramView,
)
from app.domain.programs import (
    DayState,
    HabitIntent,
    HabitKind,
    HabitTarget,
    HabitUnit,
    Mood,
    Program,
    ProgramDay,
    ProgramIntent,
    ProgramStatus,
    TargetKind,
    TemplateCode,
    WeekResult,
    WeekSummary,
)

ClockTime = Annotated[
    str, StringConstraints(strict=True, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
]
Timezone = Annotated[str, Field(min_length=1, max_length=128, strict=True)]
Version = Annotated[int, Field(ge=1, strict=True)]


def _time(value: str | None) -> time | None:
    return None if value is None else time.fromisoformat(value)


def _clock(value: time | None) -> str | None:
    return None if value is None else value.strftime("%H:%M")


# ----------------------------------------------------------------------- requests


class HabitTargetSchema(ClosedSchema):
    from_week: int = Field(ge=1, le=26, strict=True)
    amount: int | None = Field(default=None, ge=1, le=100_000, strict=True)
    time: ClockTime | None = None


class HabitInput(ClosedSchema):
    name: str = Field(min_length=1, max_length=40, strict=True)
    kind: HabitKind
    target_kind: TargetKind
    unit: HabitUnit | None = None
    targets: list[HabitTargetSchema] = Field(default_factory=list, max_length=26)
    points: int = Field(ge=1, le=10, strict=True)
    weekdays: list[Annotated[int, Field(ge=1, le=7, strict=True)]] = Field(
        min_length=1,
        max_length=7,
        description="ISO weekdays, 1 is Monday. A day that is off is a rest day.",
    )
    reminder_time: ClockTime | None = None

    def intent(self) -> HabitIntent:
        return HabitIntent(
            name=self.name,
            kind=self.kind,
            target_kind=self.target_kind,
            points=self.points,
            unit=self.unit,
            targets=tuple(
                HabitTarget(target.from_week, target.amount, _time(target.time))
                for target in self.targets
            ),
            weekdays=tuple(self.weekdays),
            reminder_time=_time(self.reminder_time),
        )


class HabitEditInput(HabitInput):
    id: UUID | None = Field(
        default=None, description="An existing habit. Leave out for a new one."
    )


class CreateProgramRequest(ClosedSchema):
    timezone: Timezone
    name: str = Field(min_length=1, max_length=60, strict=True)
    template_code: TemplateCode = TemplateCode.BLANK
    start_date: date
    length_weeks: int = Field(ge=1, le=26, strict=True)
    check_in_time: ClockTime | None = None
    habits: list[HabitInput] = Field(min_length=1, max_length=10)

    @field_validator("start_date", mode="before")
    @classmethod
    def explicit_date(cls, value: object) -> object:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError("An ISO date is required")
        return value

    def intent(self) -> ProgramIntent:
        return ProgramIntent(
            name=self.name,
            template_code=self.template_code,
            start_date=self.start_date,
            length_weeks=self.length_weeks,
            check_in_time=_time(self.check_in_time),
            habits=tuple(habit.intent() for habit in self.habits),
        )


class EditProgramRequest(ClosedSchema):
    timezone: Timezone
    expected_version: Version
    name: str = Field(min_length=1, max_length=60, strict=True)
    check_in_time: ClockTime | None = None
    habits: list[HabitEditInput] = Field(min_length=1, max_length=10)

    def edit(self) -> ProgramEdit:
        return ProgramEdit(
            self.name,
            _time(self.check_in_time),
            tuple(HabitEdit(habit.id, habit.intent()) for habit in self.habits),
        )


class ProgramActionRequest(ClosedSchema):
    timezone: Timezone
    expected_version: Version


class HabitMarkInput(ClosedSchema):
    habit_id: UUID
    is_done: StrictBool | None = Field(
        description="true done, false not done, null clears the answer"
    )


class LogDayRequest(ClosedSchema):
    timezone: Timezone
    marks: list[HabitMarkInput] = Field(default_factory=list, max_length=10)
    food_note: str | None = Field(default=None, max_length=500, strict=True)
    mood: Mood | None = None
    is_check_in: StrictBool = False

    def log(self) -> DayLog:
        given = self.model_fields_set
        return DayLog(
            marks=tuple((mark.habit_id, mark.is_done) for mark in self.marks),
            food_note=self.food_note if "food_note" in given else UNSET,
            mood=self.mood if "mood" in given else UNSET,
            is_check_in=self.is_check_in,
        )


class ProgramsTimezoneQuery(ClosedSchema):
    timezone: Timezone


# ----------------------------------------------------------------------- responses


class HabitResponse(ClosedSchema):
    id: UUID
    name: str
    kind: HabitKind
    target_kind: TargetKind
    unit: HabitUnit | None
    targets: list[HabitTargetSchema]
    points: int
    weekdays: list[int]
    reminder_time: ClockTime | None


class DayEntryResponse(ClosedSchema):
    habit_id: UUID
    points: int
    is_rest_day: bool
    is_done: bool | None


class LoggableDayResponse(ClosedSchema):
    """Today or yesterday, ready to be logged."""

    local_date: date
    is_today: bool
    is_logged: bool
    score: int = Field(ge=0, le=10)
    done_count: int
    habit_count: int
    entries: list[DayEntryResponse]
    food_note: str | None
    mood: Mood | None
    checked_in_at: datetime | None

    @classmethod
    def build(cls, day: ProgramDay, view: ProgramView) -> "LoggableDayResponse":
        return cls(
            local_date=day.local_date,
            is_today=day.local_date == view.today,
            is_logged=view.program.day_on(day.local_date) is not None,
            score=day.score,
            done_count=sum(entry.earned for entry in day.entries),
            habit_count=len(day.entries),
            entries=[DayEntryResponse.model_validate(entry) for entry in day.entries],
            food_note=day.food_note,
            mood=day.mood,
            checked_in_at=day.checked_in_at,
        )


class WeekDayResponse(ClosedSchema):
    local_date: date
    state: DayState
    score: int | None


class HabitRateResponse(ClosedSchema):
    habit_id: UUID
    name: str
    kind: HabitKind
    done: int
    rest_days: int
    out_of: int


class WeekInsightResponse(ClosedSchema):
    code: Literal["not_enough_data", "on_track", "habit_behind"]
    habit_id: UUID | None
    done: int | None
    out_of: int | None


class WeekResponse(ClosedSchema):
    number: int
    start_date: date
    end_date: date
    result: WeekResult
    average_score: float | None
    logged_days: int
    required_days: int
    days: list[WeekDayResponse]
    habits: list[HabitRateResponse]
    insight: WeekInsightResponse

    @classmethod
    def build(cls, week: WeekSummary) -> "WeekResponse":
        return cls(
            number=week.number,
            start_date=week.start_date,
            end_date=week.end_date,
            result=week.result,
            average_score=(
                None if week.average_score is None else float(week.average_score)
            ),
            logged_days=week.logged_days,
            required_days=week.required_days,
            days=[WeekDayResponse.model_validate(day) for day in week.days],
            habits=[HabitRateResponse.model_validate(rate) for rate in week.habits],
            insight=WeekInsightResponse.model_validate(week.insight),
        )


class WeekResultResponse(ClosedSchema):
    number: int
    result: WeekResult


class ProgramResponse(ClosedSchema):
    id: UUID
    name: str
    template_code: TemplateCode
    status: ProgramStatus
    start_date: date
    end_date: date
    ended_on: date | None
    length_weeks: int
    day_number: int = Field(description="1 on the first day; 0 before it starts")
    day_count: int
    check_in_time: ClockTime | None
    habits: list[HabitResponse]
    loggable_days: list[LoggableDayResponse]
    current_week: WeekResponse
    weeks: list[WeekResultResponse]
    version: int
    local_date: date

    @classmethod
    def build(cls, view: ProgramView) -> "ProgramResponse":
        program = view.program
        return cls(
            id=program.id,
            name=program.name,
            template_code=program.template_code,
            status=view.status,
            start_date=program.start_date,
            end_date=program.end_date,
            ended_on=program.ended_on,
            length_weeks=program.length_weeks,
            day_number=_day_number(program, view.today),
            day_count=program.length_weeks * 7,
            check_in_time=_clock(program.check_in_time),
            habits=[
                HabitResponse(
                    id=habit.id,
                    name=habit.intent.name,
                    kind=habit.intent.kind,
                    target_kind=habit.intent.target_kind,
                    unit=habit.intent.unit,
                    targets=[
                        HabitTargetSchema(
                            from_week=target.from_week,
                            amount=target.amount,
                            time=_clock(target.at),
                        )
                        for target in habit.intent.targets
                    ],
                    points=habit.intent.points,
                    weekdays=list(habit.intent.weekdays),
                    reminder_time=_clock(habit.intent.reminder_time),
                )
                for habit in program.active_habits
            ],
            loggable_days=[
                LoggableDayResponse.build(day, view) for day in view.loggable
            ],
            current_week=WeekResponse.build(view.current_week),
            weeks=[
                WeekResultResponse(number=number, result=result)
                for number, result in view.weeks
            ],
            version=program.version,
            local_date=view.today,
        )


def _day_number(program: Program, today: date) -> int:
    last = program.ended_on or program.end_date
    return max(0, (min(today, last) - program.start_date).days + 1)


class PastProgramResponse(ClosedSchema):
    id: UUID
    name: str
    status: ProgramStatus
    start_date: date
    end_date: date
    ended_on: date | None
    length_weeks: int
    weeks_completed: int
    average_score: float | None

    @classmethod
    def build(cls, past: PastProgram) -> "PastProgramResponse":
        program = past.program
        return cls(
            id=program.id,
            name=program.name,
            status=past.status,
            start_date=program.start_date,
            end_date=program.end_date,
            ended_on=program.ended_on,
            length_weeks=program.length_weeks,
            weeks_completed=past.weeks_completed,
            average_score=(
                None if past.average_score is None else float(past.average_score)
            ),
        )


class ProgramsOverviewResponse(ClosedSchema):
    contract_version: Literal["1.0"]
    local_date: date
    current: ProgramResponse | None
    past: list[PastProgramResponse]

    @classmethod
    def build(cls, overview: ProgramsOverview) -> "ProgramsOverviewResponse":
        return cls(
            contract_version="1.0",
            local_date=overview.today,
            current=(
                None
                if overview.current is None
                else ProgramResponse.build(overview.current)
            ),
            past=[PastProgramResponse.build(item) for item in overview.past],
        )
