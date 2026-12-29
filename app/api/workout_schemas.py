"""Closed HTTP contracts for Workout v1.

Loads are whole grams and distances whole meters, so a value never changes when the app shows
it in other units. An empty amount means "not done". It is never sent as zero.
"""

from datetime import date, datetime, time
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BeforeValidator, Field, StrictBool

from app.api.planning_schemas import ClosedSchema
from app.api.program_schemas import ClockTime
from app.application.workouts import WorkoutOverview, WorkoutPage
from app.domain.workouts import (
    MAX_DISTANCE_METERS,
    MAX_ENTRIES,
    MAX_LOAD_GRAMS,
    MAX_PLAN_EXERCISES,
    MAX_PLAN_SETS,
    MAX_SESSIONS,
    MAX_SETS,
    NOTE_LIMIT,
    Area,
    DayChange,
    DayChoiceKind,
    DaySetup,
    DaySetupIntent,
    Exercise,
    Experience,
    Goal,
    Measure,
    PlanExercise,
    PlanIntent,
    PlanSessionIntent,
    PlanSource,
    RestFeeling,
    SetupChange,
    SetupExercise,
    WeightUnit,
    Workout,
    WorkoutEntry,
    WorkoutIntent,
    WorkoutPlan,
    WorkoutSet,
)


def _iso_date(value: object) -> object:
    if type(value) is not date and not (isinstance(value, str) and len(value) == 10):
        raise ValueError("An ISO date is required")
    return value


def _timestamp(value: object) -> object:
    if not isinstance(value, (str, datetime)):
        raise ValueError("A timestamp with an offset is required")
    return value


LocalDate = Annotated[date, BeforeValidator(_iso_date)]
Timestamp = Annotated[AwareDatetime, BeforeValidator(_timestamp)]
Timezone = Annotated[str, Field(min_length=1, max_length=128, strict=True)]
Version = Annotated[int, Field(ge=1, strict=True)]
Weekday = Annotated[int, Field(ge=1, le=7, strict=True)]
ExerciseKey = Annotated[
    str, Field(strict=True, max_length=64, pattern=r"^[a-z][a-z0-9_]{0,63}$")
]
# The most of any measure. Each measure has its own limit in the domain.
Amount = Annotated[int, Field(ge=1, le=30_000, strict=True)]
Load = Annotated[int, Field(ge=0, le=MAX_LOAD_GRAMS, strict=True)]
Distance = Annotated[int, Field(ge=1, le=MAX_DISTANCE_METERS, strict=True)]
Note = Annotated[str, Field(max_length=NOTE_LIMIT, strict=True)]


# ------------------------------------------------------------------ shared shapes


class ExerciseFields(ClosedSchema):
    exercise_key: ExerciseKey
    exercise_name: str = Field(min_length=1, max_length=60, strict=True)
    measure: Measure = Field(
        description="What one set is counted in. Only load_reps has a load."
    )
    area: Area

    def exercise(self) -> Exercise:
        return Exercise(self.exercise_key, self.exercise_name, self.measure, self.area)

    @staticmethod
    def of(exercise: Exercise) -> dict:
        return {
            "exercise_key": exercise.key,
            "exercise_name": exercise.name,
            "measure": exercise.measure,
            "area": exercise.area,
        }


class PlanExerciseSchema(ExerciseFields):
    set_count: int = Field(ge=1, le=MAX_PLAN_SETS, strict=True)
    target_amount: Amount
    start_load_grams: Load | None = None


class SetupExerciseSchema(ExerciseFields):
    change: SetupChange = Field(
        description="added to the session, changed numbers, or left out on this day"
    )
    set_count: int = Field(ge=1, le=MAX_PLAN_SETS, strict=True)
    target_amount: Amount
    load_grams: Load | None = Field(
        default=None, description="Empty when nobody said a weight"
    )
    set_amounts: list[Amount] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_PLAN_SETS,
        description="One for each set, only when the sets differ",
    )


class WorkoutSetSchema(ClosedSchema):
    amount: Amount | None = Field(description="Empty when the set was not done")
    load_grams: Load | None = None
    distance_meters: Distance | None = None


class WorkoutEntrySchema(ExerciseFields):
    planned_set_count: int = Field(ge=0, le=MAX_SETS, strict=True)
    target_amount: Amount
    target_load_grams: Load | None = None
    goal_amount: Amount = Field(
        description="The amount the plan works up to before the load goes up"
    )
    is_skipped: StrictBool = False
    replaces_exercise_key: ExerciseKey | None = None
    replaces_exercise_name: str | None = Field(
        default=None, min_length=1, max_length=60, strict=True
    )
    sets: list[WorkoutSetSchema] = Field(max_length=MAX_SETS)

    def entry(self) -> WorkoutEntry:
        return WorkoutEntry(
            exercise=self.exercise(),
            planned_set_count=self.planned_set_count,
            target_amount=self.target_amount,
            goal_amount=self.goal_amount,
            sets=tuple(
                WorkoutSet(item.amount, item.load_grams, item.distance_meters)
                for item in self.sets
            ),
            target_load_grams=self.target_load_grams,
            is_skipped=self.is_skipped,
            replaces_key=self.replaces_exercise_key,
            replaces_name=self.replaces_exercise_name,
        )

    @classmethod
    def build(cls, entry: WorkoutEntry) -> "WorkoutEntrySchema":
        return cls(
            **cls.of(entry.exercise),
            planned_set_count=entry.planned_set_count,
            target_amount=entry.target_amount,
            target_load_grams=entry.target_load_grams,
            goal_amount=entry.goal_amount,
            is_skipped=entry.is_skipped,
            replaces_exercise_key=entry.replaces_key,
            replaces_exercise_name=entry.replaces_name,
            sets=[WorkoutSetSchema.model_validate(item) for item in entry.sets],
        )


# ------------------------------------------------------------------ requests


class WorkoutTimezoneQuery(ClosedSchema):
    timezone: Timezone


class DeletePlanQuery(WorkoutTimezoneQuery):
    expected_version: int = Field(ge=1)


class WorkoutHistoryQuery(ClosedSchema):
    limit: int = Field(default=50, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=1024)


class PlanSessionInput(ClosedSchema):
    id: UUID | None = Field(
        default=None, description="A session of the plan. Leave out for a new one."
    )
    name: str = Field(min_length=1, max_length=40, strict=True)
    exercises: list[PlanExerciseSchema] = Field(
        min_length=1, max_length=MAX_PLAN_EXERCISES
    )


class SavePlanRequest(ClosedSchema):
    timezone: Timezone
    expected_version: Version | None = Field(
        default=None,
        description="The version that was read. Leave out for a first plan.",
    )
    start_over: StrictBool = Field(
        default=False,
        description="true replaces the plan and begins again at its first session",
    )
    source: PlanSource
    goal: Goal | None = None
    experience: Experience | None = None
    weight_unit: WeightUnit
    weekdays: list[Weekday] = Field(
        min_length=1, max_length=7, description="ISO weekdays, 1 is Monday"
    )
    sessions: list[PlanSessionInput] = Field(min_length=1, max_length=MAX_SESSIONS)

    def intent(self) -> PlanIntent:
        return PlanIntent(
            source=self.source,
            weight_unit=self.weight_unit,
            weekdays=tuple(self.weekdays),
            sessions=tuple(
                PlanSessionIntent(
                    session.id,
                    session.name,
                    tuple(
                        PlanExercise(
                            item.exercise(),
                            item.set_count,
                            item.target_amount,
                            item.start_load_grams,
                        )
                        for item in session.exercises
                    ),
                )
                for session in self.sessions
            ),
            goal=self.goal,
            experience=self.experience,
        )


class SaveWorkoutRequest(ClosedSchema):
    timezone: Timezone
    expected_version: Version | None = Field(
        default=None, description="Leave out for a new workout, give it to correct one"
    )
    name: str = Field(min_length=1, max_length=40, strict=True)
    local_date: LocalDate
    started_at: Timestamp
    finished_at: Timestamp
    note: Note | None = None
    plan_session_id: UUID | None = None
    takes_plan_turn: StrictBool = Field(
        default=False,
        description="true when it was the plan's next session, so the plan moves on",
    )
    entries: list[WorkoutEntrySchema] = Field(min_length=1, max_length=MAX_ENTRIES)

    def intent(self) -> WorkoutIntent:
        return WorkoutIntent(
            name=self.name,
            local_date=self.local_date,
            started_at=self.started_at,
            finished_at=self.finished_at,
            entries=tuple(entry.entry() for entry in self.entries),
            note=self.note,
            plan_session_id=self.plan_session_id,
            takes_plan_turn=self.takes_plan_turn,
        )


class DayChangeInput(ClosedSchema):
    local_date: LocalDate
    choice: DayChoiceKind | None = Field(description="null takes the choice away again")
    plan_session_id: UUID | None = Field(
        default=None, description="The session that is left out. Only with skipped."
    )


class ChangeDaysRequest(ClosedSchema):
    timezone: Timezone
    changes: list[DayChangeInput] = Field(min_length=1, max_length=7)

    def day_changes(self) -> tuple[DayChange, ...]:
        return tuple(
            DayChange(item.local_date, item.choice, item.plan_session_id)
            for item in self.changes
        )


class SaveRestNoteRequest(ClosedSchema):
    timezone: Timezone
    feeling: RestFeeling | None
    note: Note | None


class SaveDaySetupRequest(ClosedSchema):
    timezone: Timezone
    plan_session_id: UUID | None = Field(
        default=None,
        description="Another session of the plan than the one that is next",
    )
    start_time: ClockTime | None = Field(
        default=None, description="On the phone's own clock"
    )
    exercises: list[SetupExerciseSchema] = Field(
        default_factory=list, max_length=MAX_ENTRIES
    )

    def intent(self) -> DaySetupIntent:
        return DaySetupIntent(
            self.plan_session_id,
            None if self.start_time is None else time.fromisoformat(self.start_time),
            tuple(
                SetupExercise(
                    item.change,
                    item.exercise(),
                    item.set_count,
                    item.target_amount,
                    item.load_grams,
                    None if item.set_amounts is None else tuple(item.set_amounts),
                )
                for item in self.exercises
            ),
        )


class SaveNextTargetRequest(ClosedSchema):
    timezone: Timezone
    target_amount: Amount
    load_grams: Load | None = None


# ------------------------------------------------------------------ responses


class ScheduleResponse(ClosedSchema):
    from_date: date
    weekdays: list[int]


class PlanSessionResponse(ClosedSchema):
    id: UUID
    name: str
    exercises: list[PlanExerciseSchema]


class WorkoutPlanResponse(ClosedSchema):
    id: UUID
    source: PlanSource
    goal: Goal | None
    experience: Experience | None
    weight_unit: WeightUnit
    schedules: list[ScheduleResponse] = Field(
        description="Oldest first. Each one counts from its date until the next one."
    )
    sessions: list[PlanSessionResponse]
    rotation_from: datetime = Field(
        description="Turns taken before this moment belong to an older plan"
    )
    version: int

    @classmethod
    def build(cls, plan: WorkoutPlan) -> "WorkoutPlanResponse":
        return cls(
            id=plan.id,
            source=plan.source,
            goal=plan.goal,
            experience=plan.experience,
            weight_unit=plan.weight_unit,
            schedules=[
                ScheduleResponse(from_date=item.from_date, weekdays=list(item.weekdays))
                for item in plan.schedules
            ],
            sessions=[
                PlanSessionResponse(
                    id=session.id,
                    name=session.name,
                    exercises=[
                        PlanExerciseSchema(
                            **ExerciseFields.of(item.exercise),
                            set_count=item.set_count,
                            target_amount=item.target_amount,
                            start_load_grams=item.start_load_grams,
                        )
                        for item in session.exercises
                    ],
                )
                for session in plan.sessions
            ],
            rotation_from=plan.rotation_from,
            version=plan.version,
        )


class WorkoutResponse(ClosedSchema):
    id: UUID
    name: str
    local_date: date
    started_at: datetime
    finished_at: datetime
    note: str | None
    plan_session_id: UUID | None
    plan_session_position: int | None
    takes_plan_turn: bool
    entries: list[WorkoutEntrySchema]
    version: int

    @classmethod
    def build(cls, workout: Workout) -> "WorkoutResponse":
        return cls(
            id=workout.id,
            name=workout.name,
            local_date=workout.local_date,
            started_at=workout.started_at,
            finished_at=workout.finished_at,
            note=workout.note,
            plan_session_id=workout.plan_session_id,
            plan_session_position=workout.plan_session_position,
            takes_plan_turn=workout.takes_plan_turn,
            entries=[WorkoutEntrySchema.build(entry) for entry in workout.entries],
            version=workout.version,
        )


class DayChoiceResponse(ClosedSchema):
    local_date: date
    choice: DayChoiceKind
    plan_session_id: UUID | None
    plan_session_position: int | None
    decided_at: datetime


class RestNoteResponse(ClosedSchema):
    local_date: date
    feeling: RestFeeling | None
    note: str | None


class DaySetupResponse(ClosedSchema):
    local_date: date
    plan_session_id: UUID | None
    start_time: str | None
    exercises: list[SetupExerciseSchema]
    set_at: datetime = Field(
        description="A day choice made after this moment counts more than the setup"
    )

    @classmethod
    def build(cls, setup: DaySetup) -> "DaySetupResponse":
        return cls(
            local_date=setup.local_date,
            plan_session_id=setup.plan_session_id,
            start_time=(
                None
                if setup.start_time is None
                else setup.start_time.isoformat(timespec="minutes")
            ),
            exercises=[
                SetupExerciseSchema(
                    **ExerciseFields.of(item.exercise),
                    change=item.change,
                    set_count=item.set_count,
                    target_amount=item.target_amount,
                    load_grams=item.load_grams,
                    set_amounts=(
                        None if item.set_amounts is None else list(item.set_amounts)
                    ),
                )
                for item in setup.exercises
            ],
            set_at=setup.set_at,
        )


class NextTargetResponse(ClosedSchema):
    exercise_key: str
    target_amount: int
    load_grams: int | None
    set_at: datetime


class WorkoutOverviewResponse(ClosedSchema):
    contract_version: Literal["1.0"]
    local_date: date
    plan: WorkoutPlanResponse | None
    recent_workouts: list[WorkoutResponse] = Field(
        description="The last 40, newest first"
    )
    has_more_workouts: bool
    day_choices: list[DayChoiceResponse]
    rest_notes: list[RestNoteResponse]
    next_targets: list[NextTargetResponse] = Field(
        description="Chosen by the person. A workout finished after set_at uses it up."
    )
    day_setups: list[DaySetupResponse] = Field(
        description="What was prepared for single days. It never changes the plan."
    )

    @classmethod
    def build(cls, overview: WorkoutOverview) -> "WorkoutOverviewResponse":
        return cls(
            contract_version="1.0",
            local_date=overview.today,
            plan=(
                None
                if overview.plan is None
                else WorkoutPlanResponse.build(overview.plan)
            ),
            recent_workouts=[WorkoutResponse.build(item) for item in overview.recent],
            has_more_workouts=overview.has_more,
            day_choices=[
                DayChoiceResponse(
                    local_date=item.local_date,
                    choice=item.kind,
                    plan_session_id=item.plan_session_id,
                    plan_session_position=item.plan_session_position,
                    decided_at=item.decided_at,
                )
                for item in overview.choices
            ],
            rest_notes=[
                RestNoteResponse.model_validate(item) for item in overview.rest_notes
            ],
            next_targets=[
                NextTargetResponse.model_validate(item)
                for item in overview.next_targets
            ],
            day_setups=[DaySetupResponse.build(item) for item in overview.day_setups],
        )


class WorkoutHistoryResponse(ClosedSchema):
    items: list[WorkoutResponse]
    next_cursor: str | None
    has_more: bool

    @classmethod
    def build(cls, page: WorkoutPage) -> "WorkoutHistoryResponse":
        return cls(
            items=[WorkoutResponse.build(item) for item in page.items],
            next_cursor=page.next_cursor,
            has_more=page.has_more,
        )
