"""PostgreSQL Workout repository, Unit of Work and composition."""

import logging
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from typing import Never
from uuid import UUID, uuid4

from sqlalchemy import delete, func, insert, select, tuple_, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.application.workouts import WorkoutService
from app.domain.workouts import (
    ALL_WEEKDAYS,
    Area,
    DayChoice,
    DayChoiceKind,
    DaySetup,
    Exercise,
    Experience,
    Goal,
    Measure,
    NextTarget,
    PlanExercise,
    PlanSession,
    PlanSource,
    RestFeeling,
    RestNote,
    Schedule,
    SetupChange,
    SetupExercise,
    WeightUnit,
    Workout,
    WorkoutEntry,
    WorkoutPlan,
    WorkoutSet,
    WorkoutUnavailableError,
)
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_session_factory
from app.infrastructure.database_diagnostics import (
    log_database_failure,
    raise_safe_database_error,
)
from app.infrastructure.onboarding import SqlAlchemyOnboardingUnitOfWork
from app.infrastructure.workout_models import (
    WorkoutDayChoiceModel,
    WorkoutSetupExerciseModel,
    WorkoutDaySetupModel,
    WorkoutEntryModel,
    WorkoutModel,
    WorkoutNextTargetModel,
    WorkoutPlanExerciseModel,
    WorkoutPlanModel,
    WorkoutPlanScheduleModel,
    WorkoutPlanSessionModel,
    WorkoutRestNoteModel,
    WorkoutSetModel,
)

LOGGER = logging.getLogger("pos.workouts.persistence")
_NO_SYNC = {"synchronize_session": False}


def _mask(weekdays: tuple[int, ...]) -> int:
    return sum(1 << (day - 1) for day in weekdays)


def _weekdays(mask: int) -> tuple[int, ...]:
    return tuple(day for day in ALL_WEEKDAYS if mask & (1 << (day - 1)))


def _exercise(row) -> Exercise:
    return Exercise(
        row.exercise_key,
        row.exercise_name,
        Measure(row.measure_kind),
        Area(row.area_code),
    )


def _exercise_values(exercise: Exercise) -> dict:
    return {
        "exercise_key": exercise.key,
        "exercise_name": exercise.name,
        "measure_kind": exercise.measure.value,
        "area_code": exercise.area.value,
    }


class SqlAlchemyWorkoutRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def lock_account(self, account_id: UUID) -> None:
        self._session.execute(
            select(UserAccountModel.id)
            .where(UserAccountModel.id == account_id)
            .with_for_update()
        )

    def _insert(self, model, rows: Iterable[dict]) -> None:
        rows = list(rows)
        if rows:
            self._session.execute(insert(model.__table__), rows)

    # ------------------------------------------------------------------ plan

    def plan(self, account_id: UUID) -> WorkoutPlan | None:
        model = self._session.scalar(
            select(WorkoutPlanModel)
            .where(WorkoutPlanModel.user_account_id == account_id)
            .execution_options(populate_existing=True)
        )
        if model is None:
            return None
        exercises: dict[UUID, list[PlanExercise]] = defaultdict(list)
        for row in self._session.execute(
            select(WorkoutPlanExerciseModel.__table__)
            .join(
                WorkoutPlanSessionModel,
                WorkoutPlanSessionModel.id
                == WorkoutPlanExerciseModel.workout_plan_session_id,
            )
            .where(WorkoutPlanSessionModel.workout_plan_id == model.id)
            .order_by(WorkoutPlanExerciseModel.position)
        ):
            exercises[row.workout_plan_session_id].append(
                PlanExercise(
                    _exercise(row),
                    row.set_count,
                    row.target_amount,
                    row.start_load_grams,
                )
            )
        sessions = self._session.execute(
            select(WorkoutPlanSessionModel.id, WorkoutPlanSessionModel.name)
            .where(WorkoutPlanSessionModel.workout_plan_id == model.id)
            .order_by(WorkoutPlanSessionModel.position)
        ).all()
        schedules = self._session.execute(
            select(
                WorkoutPlanScheduleModel.from_date,
                WorkoutPlanScheduleModel.weekday_mask,
            )
            .where(WorkoutPlanScheduleModel.workout_plan_id == model.id)
            .order_by(WorkoutPlanScheduleModel.from_date)
        ).all()
        return WorkoutPlan(
            id=model.id,
            user_account_id=model.user_account_id,
            source=PlanSource(model.source_kind),
            goal=None if model.goal_code is None else Goal(model.goal_code),
            experience=(
                None
                if model.experience_code is None
                else Experience(model.experience_code)
            ),
            weight_unit=WeightUnit(model.weight_unit),
            sessions=tuple(
                PlanSession(row.id, row.name, tuple(exercises[row.id]))
                for row in sessions
            ),
            schedules=tuple(
                Schedule(row.from_date, _weekdays(row.weekday_mask))
                for row in schedules
            ),
            rotation_from=model.rotation_from,
            created_at=model.created_at,
            updated_at=model.updated_at,
            version=model.version,
        )

    def save_plan(self, plan: WorkoutPlan) -> None:
        """Writes the whole plan. The caller holds the account's row lock."""
        values = {
            "source_kind": plan.source.value,
            "goal_code": None if plan.goal is None else plan.goal.value,
            "experience_code": (
                None if plan.experience is None else plan.experience.value
            ),
            "weight_unit": plan.weight_unit.value,
            "rotation_from": plan.rotation_from,
            "created_at": plan.created_at,
            "updated_at": plan.updated_at,
            "version": plan.version,
        }
        changed = self._session.execute(
            update(WorkoutPlanModel)
            .where(
                WorkoutPlanModel.id == plan.id,
                WorkoutPlanModel.user_account_id == plan.user_account_id,
            )
            .values(**values),
            execution_options=_NO_SYNC,
        )
        if changed.rowcount == 0:
            # A new plan takes the place of the old one.
            self.delete_plan(plan.user_account_id)
            self._insert(
                WorkoutPlanModel,
                [{"id": plan.id, "user_account_id": plan.user_account_id, **values}],
            )
        known = set(
            self._session.scalars(
                select(WorkoutPlanSessionModel.id).where(
                    WorkoutPlanSessionModel.workout_plan_id == plan.id
                )
            )
        )
        kept = {session.id for session in plan.sessions}
        # Sessions keep their row, because finished workouts point at them.
        self._session.execute(
            delete(WorkoutPlanSessionModel).where(
                WorkoutPlanSessionModel.workout_plan_id == plan.id,
                WorkoutPlanSessionModel.id.not_in(kept),
            ),
            execution_options=_NO_SYNC,
        )
        for position, session in enumerate(plan.sessions):
            if session.id in known:
                self._session.execute(
                    update(WorkoutPlanSessionModel)
                    .where(WorkoutPlanSessionModel.id == session.id)
                    .values(position=position, name=session.name),
                    execution_options=_NO_SYNC,
                )
        self._insert(
            WorkoutPlanSessionModel,
            (
                {
                    "id": session.id,
                    "workout_plan_id": plan.id,
                    "position": position,
                    "name": session.name,
                }
                for position, session in enumerate(plan.sessions)
                if session.id not in known
            ),
        )
        self._session.execute(
            delete(WorkoutPlanExerciseModel).where(
                WorkoutPlanExerciseModel.workout_plan_session_id.in_(kept)
            ),
            execution_options=_NO_SYNC,
        )
        self._insert(
            WorkoutPlanExerciseModel,
            (
                {
                    "id": uuid4(),
                    "workout_plan_session_id": session.id,
                    "position": position,
                    **_exercise_values(item.exercise),
                    "set_count": item.set_count,
                    "target_amount": item.target_amount,
                    "start_load_grams": item.start_load_grams,
                }
                for session in plan.sessions
                for position, item in enumerate(session.exercises)
            ),
        )
        self._session.execute(
            delete(WorkoutPlanScheduleModel).where(
                WorkoutPlanScheduleModel.workout_plan_id == plan.id
            ),
            execution_options=_NO_SYNC,
        )
        self._insert(
            WorkoutPlanScheduleModel,
            (
                {
                    "id": uuid4(),
                    "workout_plan_id": plan.id,
                    "from_date": item.from_date,
                    "weekday_mask": _mask(item.weekdays),
                }
                for item in plan.schedules
            ),
        )

    def delete_plan(self, account_id: UUID) -> None:
        self._session.execute(
            delete(WorkoutPlanModel).where(
                WorkoutPlanModel.user_account_id == account_id
            ),
            execution_options=_NO_SYNC,
        )

    # ------------------------------------------------------------------ workouts

    def workout(self, account_id: UUID, workout_id: UUID) -> Workout | None:
        found = self._load(
            self._session.execute(
                select(WorkoutModel.__table__).where(
                    WorkoutModel.user_account_id == account_id,
                    WorkoutModel.id == workout_id,
                )
            ).all()
        )
        return found[0] if found else None

    def is_id_taken(self, workout_id: UUID) -> bool:
        return (
            self._session.scalar(
                select(WorkoutModel.id).where(WorkoutModel.id == workout_id)
            )
            is not None
        )

    def count_on(self, account_id: UUID, day: date) -> int:
        return (
            self._session.scalar(
                select(func.count())
                .select_from(WorkoutModel)
                .where(
                    WorkoutModel.user_account_id == account_id,
                    WorkoutModel.local_date == day,
                )
            )
            or 0
        )

    def workouts(
        self, account_id: UUID, limit: int, before: tuple[datetime, UUID] | None = None
    ) -> list[Workout]:
        query = select(WorkoutModel.__table__).where(
            WorkoutModel.user_account_id == account_id
        )
        if before is not None:
            query = query.where(
                tuple_(WorkoutModel.finished_at, WorkoutModel.id) < before
            )
        return self._load(
            self._session.execute(
                query.order_by(
                    WorkoutModel.finished_at.desc(), WorkoutModel.id.desc()
                ).limit(limit)
            ).all()
        )

    def _load(self, rows: Sequence) -> list[Workout]:
        """Three queries, however many workouts, exercises or sets there are."""
        if not rows:
            return []
        ids = [row.id for row in rows]
        entry_rows = self._session.execute(
            select(WorkoutEntryModel.__table__)
            .where(WorkoutEntryModel.workout_id.in_(ids))
            .order_by(WorkoutEntryModel.position)
        ).all()
        sets: dict[UUID, list[WorkoutSet]] = defaultdict(list)
        for row in self._session.execute(
            select(WorkoutSetModel.__table__)
            .where(
                WorkoutSetModel.workout_entry_id.in_([entry.id for entry in entry_rows])
            )
            .order_by(WorkoutSetModel.position)
        ):
            sets[row.workout_entry_id].append(
                WorkoutSet(row.amount, row.load_grams, row.distance_meters)
            )
        entries: dict[UUID, list[WorkoutEntry]] = defaultdict(list)
        for row in entry_rows:
            entries[row.workout_id].append(
                WorkoutEntry(
                    exercise=_exercise(row),
                    planned_set_count=row.planned_set_count,
                    target_amount=row.target_amount,
                    goal_amount=row.goal_amount,
                    sets=tuple(sets[row.id]),
                    target_load_grams=row.target_load_grams,
                    is_skipped=row.is_skipped,
                    replaces_key=row.replaces_exercise_key,
                    replaces_name=row.replaces_exercise_name,
                )
            )
        return [
            Workout(
                id=row.id,
                user_account_id=row.user_account_id,
                name=row.name,
                local_date=row.local_date,
                started_at=row.started_at,
                finished_at=row.finished_at,
                entries=tuple(entries[row.id]),
                note=row.note,
                plan_session_id=row.workout_plan_session_id,
                plan_session_position=row.plan_session_position,
                takes_plan_turn=row.takes_plan_turn,
                created_at=row.created_at,
                updated_at=row.updated_at,
                version=row.version,
            )
            for row in rows
        ]

    def save_workout(self, workout: Workout) -> None:
        """Writes the whole workout. The caller holds the account's row lock."""
        values = {
            "name": workout.name,
            "local_date": workout.local_date,
            "started_at": workout.started_at,
            "finished_at": workout.finished_at,
            "note": workout.note,
            "updated_at": workout.updated_at,
            "version": workout.version,
        }
        changed = self._session.execute(
            update(WorkoutModel)
            .where(
                WorkoutModel.id == workout.id,
                WorkoutModel.user_account_id == workout.user_account_id,
            )
            .values(**values),
            execution_options=_NO_SYNC,
        )
        if changed.rowcount == 0:
            self._insert(
                WorkoutModel,
                [
                    {
                        "id": workout.id,
                        "user_account_id": workout.user_account_id,
                        "workout_plan_session_id": workout.plan_session_id,
                        "plan_session_position": workout.plan_session_position,
                        "takes_plan_turn": workout.takes_plan_turn,
                        "created_at": workout.created_at,
                        **values,
                    }
                ],
            )
        else:
            self._session.execute(
                delete(WorkoutEntryModel).where(
                    WorkoutEntryModel.workout_id == workout.id
                ),
                execution_options=_NO_SYNC,
            )
        entries = [
            (uuid4(), position, entry) for position, entry in enumerate(workout.entries)
        ]
        self._insert(
            WorkoutEntryModel,
            (
                {
                    "id": entry_id,
                    "workout_id": workout.id,
                    "position": position,
                    **_exercise_values(entry.exercise),
                    "replaces_exercise_key": entry.replaces_key,
                    "replaces_exercise_name": entry.replaces_name,
                    "is_skipped": entry.is_skipped,
                    "planned_set_count": entry.planned_set_count,
                    "target_amount": entry.target_amount,
                    "target_load_grams": entry.target_load_grams,
                    "goal_amount": entry.goal_amount,
                }
                for entry_id, position, entry in entries
            ),
        )
        self._insert(
            WorkoutSetModel,
            (
                {
                    "id": uuid4(),
                    "workout_entry_id": entry_id,
                    "position": position,
                    "amount": item.amount,
                    "load_grams": item.load_grams,
                    "distance_meters": item.distance_meters,
                }
                for entry_id, _, entry in entries
                for position, item in enumerate(entry.sets)
            ),
        )

    def delete_workout(self, account_id: UUID, workout_id: UUID) -> bool:
        result = self._session.execute(
            delete(WorkoutModel).where(
                WorkoutModel.user_account_id == account_id,
                WorkoutModel.id == workout_id,
            ),
            execution_options=_NO_SYNC,
        )
        return result.rowcount == 1

    # ------------------------------------------------------------------ days

    def choices(self, account_id: UUID, since: date) -> list[DayChoice]:
        return [
            DayChoice(
                row.local_date,
                DayChoiceKind(row.choice_kind),
                row.workout_plan_session_id,
                row.plan_session_position,
                row.decided_at,
            )
            for row in self._session.execute(
                select(WorkoutDayChoiceModel.__table__)
                .where(
                    WorkoutDayChoiceModel.user_account_id == account_id,
                    WorkoutDayChoiceModel.local_date >= since,
                )
                .order_by(WorkoutDayChoiceModel.local_date)
            )
        ]

    def save_choice(self, account_id: UUID, choice: DayChoice) -> None:
        self.delete_choice(account_id, choice.local_date)
        self._insert(
            WorkoutDayChoiceModel,
            [
                {
                    "id": uuid4(),
                    "user_account_id": account_id,
                    "local_date": choice.local_date,
                    "choice_kind": choice.kind.value,
                    "workout_plan_session_id": choice.plan_session_id,
                    "plan_session_position": choice.plan_session_position,
                    "decided_at": choice.decided_at,
                }
            ],
        )

    def delete_choice(self, account_id: UUID, day: date) -> None:
        self._session.execute(
            delete(WorkoutDayChoiceModel).where(
                WorkoutDayChoiceModel.user_account_id == account_id,
                WorkoutDayChoiceModel.local_date == day,
            ),
            execution_options=_NO_SYNC,
        )

    def rest_notes(self, account_id: UUID, since: date) -> list[RestNote]:
        return [
            RestNote(
                row.local_date,
                None if row.feeling_code is None else RestFeeling(row.feeling_code),
                row.note,
            )
            for row in self._session.execute(
                select(WorkoutRestNoteModel.__table__)
                .where(
                    WorkoutRestNoteModel.user_account_id == account_id,
                    WorkoutRestNoteModel.local_date >= since,
                )
                .order_by(WorkoutRestNoteModel.local_date)
            )
        ]

    def save_rest_note(self, account_id: UUID, note: RestNote) -> None:
        self.delete_rest_note(account_id, note.local_date)
        self._insert(
            WorkoutRestNoteModel,
            [
                {
                    "id": uuid4(),
                    "user_account_id": account_id,
                    "local_date": note.local_date,
                    "feeling_code": (
                        None if note.feeling is None else note.feeling.value
                    ),
                    "note": note.note,
                }
            ],
        )

    def delete_rest_note(self, account_id: UUID, day: date) -> None:
        self._session.execute(
            delete(WorkoutRestNoteModel).where(
                WorkoutRestNoteModel.user_account_id == account_id,
                WorkoutRestNoteModel.local_date == day,
            ),
            execution_options=_NO_SYNC,
        )

    def day_setups(self, account_id: UUID, since: date) -> list[DaySetup]:
        rows = self._session.execute(
            select(WorkoutDaySetupModel.__table__)
            .where(
                WorkoutDaySetupModel.user_account_id == account_id,
                WorkoutDaySetupModel.local_date >= since,
            )
            .order_by(WorkoutDaySetupModel.local_date)
        ).all()
        exercises: dict[UUID, list[SetupExercise]] = defaultdict(list)
        if rows:
            for row in self._session.execute(
                select(WorkoutSetupExerciseModel.__table__)
                .where(
                    WorkoutSetupExerciseModel.workout_day_setup_id.in_(
                        [row.id for row in rows]
                    )
                )
                .order_by(WorkoutSetupExerciseModel.position)
            ):
                exercises[row.workout_day_setup_id].append(
                    SetupExercise(
                        SetupChange(row.change_kind),
                        _exercise(row),
                        row.set_count,
                        row.target_amount,
                        row.load_grams,
                        None if row.set_amounts is None else tuple(row.set_amounts),
                    )
                )
        return [
            DaySetup(
                row.local_date,
                row.workout_plan_session_id,
                row.start_time,
                tuple(exercises[row.id]),
                row.set_at,
            )
            for row in rows
        ]

    def save_day_setup(self, account_id: UUID, setup: DaySetup) -> None:
        self.delete_day_setup(account_id, setup.local_date)
        setup_id = uuid4()
        self._insert(
            WorkoutDaySetupModel,
            [
                {
                    "id": setup_id,
                    "user_account_id": account_id,
                    "local_date": setup.local_date,
                    "workout_plan_session_id": setup.plan_session_id,
                    "start_time": setup.start_time,
                    "set_at": setup.set_at,
                }
            ],
        )
        self._insert(
            WorkoutSetupExerciseModel,
            (
                {
                    "id": uuid4(),
                    "workout_day_setup_id": setup_id,
                    "position": position,
                    "change_kind": item.change.value,
                    **_exercise_values(item.exercise),
                    "set_count": item.set_count,
                    "target_amount": item.target_amount,
                    "load_grams": item.load_grams,
                    "set_amounts": (
                        None if item.set_amounts is None else list(item.set_amounts)
                    ),
                }
                for position, item in enumerate(setup.exercises)
            ),
        )

    def delete_day_setup(self, account_id: UUID, day: date) -> None:
        self._session.execute(
            delete(WorkoutDaySetupModel).where(
                WorkoutDaySetupModel.user_account_id == account_id,
                WorkoutDaySetupModel.local_date == day,
            ),
            execution_options=_NO_SYNC,
        )

    # ------------------------------------------------------------------ next time

    def next_targets(self, account_id: UUID) -> list[NextTarget]:
        return [
            NextTarget(row.exercise_key, row.target_amount, row.load_grams, row.set_at)
            for row in self._session.execute(
                select(WorkoutNextTargetModel.__table__)
                .where(WorkoutNextTargetModel.user_account_id == account_id)
                .order_by(WorkoutNextTargetModel.exercise_key)
            )
        ]

    def save_next_target(self, account_id: UUID, target: NextTarget) -> None:
        self.delete_next_target(account_id, target.exercise_key)
        self._insert(
            WorkoutNextTargetModel,
            [
                {
                    "id": uuid4(),
                    "user_account_id": account_id,
                    "exercise_key": target.exercise_key,
                    "target_amount": target.target_amount,
                    "load_grams": target.load_grams,
                    "set_at": target.set_at,
                }
            ],
        )

    def delete_next_target(self, account_id: UUID, key: str) -> None:
        self._session.execute(
            delete(WorkoutNextTargetModel).where(
                WorkoutNextTargetModel.user_account_id == account_id,
                WorkoutNextTargetModel.exercise_key == key,
            ),
            execution_options=_NO_SYNC,
        )


class SqlAlchemyWorkoutUnitOfWork(SqlAlchemyOnboardingUnitOfWork):
    @property
    def workouts(self) -> SqlAlchemyWorkoutRepository:
        return SqlAlchemyWorkoutRepository(self._require())

    def _raise(self, operation: str, error: SQLAlchemyError) -> Never:
        log_database_failure(
            LOGGER,
            operation="workouts_transaction",
            category="unavailable",
            request_id=self._request_id,
        )
        raise_safe_database_error(
            WorkoutUnavailableError, "Workout persistence is unavailable", error
        )


class SafeWorkoutDiagnostic:
    """Codes only: never an exercise, number, note, feeling, date or identifier."""

    OPERATIONS = frozenset(
        {
            "workout_plan_save",
            "workout_plan_delete",
            "workout_save",
            "workout_delete",
            "workout_days_change",
            "workout_rest_note_save",
            "workout_day_setup_save",
            "workout_next_target_save",
            "workout_next_target_delete",
        }
    )

    def emit(self, operation: str, request_id: str) -> None:
        if operation not in self.OPERATIONS:
            return
        try:
            LOGGER.info(
                "workouts_operation_succeeded",
                extra={
                    "operation": operation,
                    "outcome": "succeeded",
                    "request_id": request_id if len(request_id) <= 64 else "redacted",
                },
            )
        except Exception:
            pass


def compose_workouts(engine) -> WorkoutService:
    factory = create_session_factory(engine)
    return WorkoutService(
        lambda request_id: SqlAlchemyWorkoutUnitOfWork(factory, request_id=request_id),
        diagnostic=SafeWorkoutDiagnostic(),
    )
