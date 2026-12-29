"""Workout use cases. Every operation is scoped to the authenticated account.

Every change can be repeated safely. The phone may lose its signal after the server saved
something, so the same request again answers with what is already there.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID, uuid4

from app.domain.planning import PlanValidationError, timezone_info, utc
from app.domain.workouts import (
    AMOUNT_LIMITS,
    CHOICE_WINDOW_DAYS,
    MAX_BACKDATE_DAYS,
    MAX_LOAD_GRAMS,
    MAX_NEXT_TARGETS,
    MAX_WORKOUTS_A_DAY,
    SETUP_WINDOW_DAYS,
    DayChange,
    DayChoice,
    DayChoiceKind,
    DaySetup,
    DaySetupIntent,
    NextTarget,
    PlanIntent,
    PlanSession,
    RestFeeling,
    RestNote,
    Schedule,
    Workout,
    WorkoutConflictError,
    WorkoutIntent,
    WorkoutLimitError,
    WorkoutNotFoundError,
    WorkoutPlan,
    WorkoutPlanNotFoundError,
    WorkoutValidationError,
    clean_note,
    cursor_decode,
    cursor_encode,
    exercise_key,
    whole,
)

RECENT_WORKOUTS = 40
RECENT_DAYS = 70


class WorkoutRepository(Protocol):
    def lock_account(self, account_id: UUID) -> None: ...
    def plan(self, account_id: UUID) -> WorkoutPlan | None: ...
    def save_plan(self, plan: WorkoutPlan) -> None: ...
    def delete_plan(self, account_id: UUID) -> None: ...
    def workout(self, account_id: UUID, workout_id: UUID) -> Workout | None: ...
    def is_id_taken(self, workout_id: UUID) -> bool: ...
    def count_on(self, account_id: UUID, day: date) -> int: ...
    def workouts(
        self, account_id: UUID, limit: int, before: tuple[datetime, UUID] | None = None
    ) -> list[Workout]: ...
    def save_workout(self, workout: Workout) -> None: ...
    def delete_workout(self, account_id: UUID, workout_id: UUID) -> bool: ...
    def choices(self, account_id: UUID, since: date) -> list[DayChoice]: ...
    def save_choice(self, account_id: UUID, choice: DayChoice) -> None: ...
    def delete_choice(self, account_id: UUID, day: date) -> None: ...
    def rest_notes(self, account_id: UUID, since: date) -> list[RestNote]: ...
    def save_rest_note(self, account_id: UUID, note: RestNote) -> None: ...
    def delete_rest_note(self, account_id: UUID, day: date) -> None: ...
    def day_setups(self, account_id: UUID, since: date) -> list[DaySetup]: ...
    def save_day_setup(self, account_id: UUID, setup: DaySetup) -> None: ...
    def delete_day_setup(self, account_id: UUID, day: date) -> None: ...
    def next_targets(self, account_id: UUID) -> list[NextTarget]: ...
    def save_next_target(self, account_id: UUID, target: NextTarget) -> None: ...
    def delete_next_target(self, account_id: UUID, key: str) -> None: ...


class WorkoutUnitOfWork(Protocol):
    @property
    def workouts(self) -> WorkoutRepository: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...
    def commit(self) -> None: ...


class WorkoutDiagnostic(Protocol):
    def emit(self, operation: str, request_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class WorkoutOverview:
    """Everything the app needs to train for a while without a signal."""

    today: date
    plan: WorkoutPlan | None
    recent: tuple[Workout, ...]
    has_more: bool
    choices: tuple[DayChoice, ...]
    rest_notes: tuple[RestNote, ...]
    next_targets: tuple[NextTarget, ...]
    day_setups: tuple[DaySetup, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkoutPage:
    items: tuple[Workout, ...]
    next_cursor: str | None

    @property
    def has_more(self) -> bool:
        return self.next_cursor is not None


class WorkoutService:
    def __init__(
        self,
        factory: Callable[[str], WorkoutUnitOfWork],
        *,
        clock: Callable[[], datetime] | None = None,
        diagnostic: WorkoutDiagnostic | None = None,
    ) -> None:
        self.factory = factory
        self.clock = clock or (lambda: datetime.now(UTC))
        self.diagnostic = diagnostic

    def _emit(self, operation: str, request_id: str) -> None:
        if self.diagnostic:
            self.diagnostic.emit(operation, request_id)

    def _today(self, timezone: str) -> date:
        try:
            return utc(self.clock()).astimezone(timezone_info(timezone)).date()
        except PlanValidationError:
            raise WorkoutValidationError("Invalid timezone") from None

    # -------------------------------------------------------------------- reads

    def _overview(
        self, unit: WorkoutUnitOfWork, account_id: UUID, today: date
    ) -> WorkoutOverview:
        store = unit.workouts
        since = today - timedelta(days=RECENT_DAYS)
        found = store.workouts(account_id, RECENT_WORKOUTS + 1)
        return WorkoutOverview(
            today,
            store.plan(account_id),
            tuple(found[:RECENT_WORKOUTS]),
            len(found) > RECENT_WORKOUTS,
            tuple(store.choices(account_id, since)),
            tuple(store.rest_notes(account_id, since)),
            tuple(store.next_targets(account_id)),
            tuple(store.day_setups(account_id, since)),
        )

    def overview(
        self, account_id: UUID, timezone: str, request_id: str
    ) -> WorkoutOverview:
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            return self._overview(unit, account_id, today)

    def history(
        self, account_id: UUID, limit: int, cursor: str | None, request_id: str
    ) -> WorkoutPage:
        whole(limit, 1, 100)
        before = None if cursor is None else cursor_decode(cursor, account_id)
        with self.factory(request_id) as unit:
            found = unit.workouts.workouts(account_id, limit + 1, before)
        items = tuple(found[:limit])
        return WorkoutPage(
            items,
            cursor_encode(account_id, items[-1]) if len(found) > limit else None,
        )

    def get(self, account_id: UUID, workout_id: UUID, request_id: str) -> Workout:
        with self.factory(request_id) as unit:
            workout = unit.workouts.workout(account_id, workout_id)
        if workout is None:
            raise WorkoutNotFoundError("Workout not found")
        return workout

    # -------------------------------------------------------------------- plan

    def save_plan(
        self,
        account_id: UUID,
        intent: PlanIntent,
        *,
        expected_version: int | None,
        start_over: bool,
        timezone: str,
        request_id: str,
    ) -> WorkoutOverview:
        intent = intent.normalized()
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            # One change at a time per account, so the checks below cannot race.
            unit.workouts.lock_account(account_id)
            current = unit.workouts.plan(account_id)
            version = None if current is None else current.version
            if version != expected_version:
                # The first answer may have been lost on the way: the same plan is not a conflict.
                if current is not None and current.matches(intent):
                    return self._overview(unit, account_id, today)
                raise WorkoutConflictError("Plan version conflicts")
            unit.workouts.save_plan(
                self._new_plan(account_id, intent, today)
                if current is None or start_over
                else self._edited_plan(current, intent, today)
            )
            result = self._overview(unit, account_id, today)
            unit.commit()
        self._emit("workout_plan_save", request_id)
        return result

    def _new_plan(
        self, account_id: UUID, intent: PlanIntent, today: date
    ) -> WorkoutPlan:
        if any(session.id is not None for session in intent.sessions):
            # A new plan has new sessions. Old IDs would carry the old turn over.
            intent = replace(
                intent,
                sessions=tuple(replace(item, id=None) for item in intent.sessions),
            )
        now = utc(self.clock())
        return WorkoutPlan(
            id=uuid4(),
            user_account_id=account_id,
            source=intent.source,
            goal=intent.goal,
            experience=intent.experience,
            weight_unit=intent.weight_unit,
            sessions=tuple(
                PlanSession(uuid4(), item.name, item.exercises)
                for item in intent.sessions
            ),
            schedules=(Schedule(today, intent.weekdays),),
            rotation_from=now,
            created_at=now,
            updated_at=now,
            version=1,
        )

    def _edited_plan(
        self, current: WorkoutPlan, intent: PlanIntent, today: date
    ) -> WorkoutPlan:
        known = {session.id for session in current.sessions}
        if not {item.id for item in intent.sessions if item.id is not None} <= known:
            raise WorkoutValidationError("Unknown session")
        schedules = current.schedules
        if intent.weekdays != current.weekdays:
            # Days before today keep the training days they had.
            schedules = (
                *(item for item in schedules if item.from_date < today),
                Schedule(today, intent.weekdays),
            )
        return replace(
            current,
            source=intent.source,
            goal=intent.goal,
            experience=intent.experience,
            weight_unit=intent.weight_unit,
            sessions=tuple(
                PlanSession(item.id or uuid4(), item.name, item.exercises)
                for item in intent.sessions
            ),
            schedules=schedules,
            updated_at=utc(self.clock()),
            version=current.version + 1,
        )

    def delete_plan(
        self, account_id: UUID, expected_version: int, timezone: str, request_id: str
    ) -> WorkoutOverview:
        """Workouts that were done stay in the history."""
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            unit.workouts.lock_account(account_id)
            current = unit.workouts.plan(account_id)
            if current is None:
                raise WorkoutPlanNotFoundError("Plan not found")
            if current.version != expected_version:
                raise WorkoutConflictError("Plan version conflicts")
            unit.workouts.delete_plan(account_id)
            result = self._overview(unit, account_id, today)
            unit.commit()
        self._emit("workout_plan_delete", request_id)
        return result

    # -------------------------------------------------------------------- workouts

    def save_workout(
        self,
        account_id: UUID,
        workout_id: UUID,
        intent: WorkoutIntent,
        *,
        expected_version: int | None,
        timezone: str,
        request_id: str,
    ) -> Workout:
        """Saves a finished workout under the ID the phone gave it, or corrects it.

        The phone keeps a workout until it hears that it was saved and may send it many times.
        """
        intent = intent.normalized()
        today = self._today(timezone)
        # One day ahead is allowed: a wrong phone clock must never cost someone a workout.
        if (
            not today - timedelta(days=MAX_BACKDATE_DAYS)
            <= intent.local_date
            <= today + timedelta(days=1)
        ):
            raise WorkoutValidationError("Invalid date")
        with self.factory(request_id) as unit:
            store = unit.workouts
            store.lock_account(account_id)
            current = store.workout(account_id, workout_id)
            now = utc(self.clock())
            if current is None:
                if expected_version is not None:
                    raise WorkoutNotFoundError("Workout not found")
                if store.is_id_taken(workout_id):
                    raise WorkoutConflictError("Workout conflicts")
                if store.count_on(account_id, intent.local_date) >= MAX_WORKOUTS_A_DAY:
                    raise WorkoutLimitError("Too many workouts on this day")
                workout = self._new_workout(store, account_id, workout_id, intent, now)
            elif current.matches(intent):
                return current
            elif current.version != expected_version:
                raise WorkoutConflictError("Workout version conflicts")
            else:
                workout = replace(
                    current,
                    name=intent.name,
                    local_date=intent.local_date,
                    started_at=intent.started_at,
                    finished_at=intent.finished_at,
                    entries=intent.entries,
                    note=intent.note,
                    updated_at=now,
                    version=current.version + 1,
                )
            store.save_workout(workout)
            unit.commit()
        self._emit("workout_save", request_id)
        return workout

    @staticmethod
    def _new_workout(
        store: WorkoutRepository,
        account_id: UUID,
        workout_id: UUID,
        intent: WorkoutIntent,
        now: datetime,
    ) -> Workout:
        plan = store.plan(account_id)
        position = (
            None
            if plan is None or intent.plan_session_id is None
            else plan.position_of(intent.plan_session_id)
        )
        # The plan may have changed while the phone had no signal. The workout still counts;
        # only its link to a session that is gone is left out.
        return Workout(
            id=workout_id,
            user_account_id=account_id,
            name=intent.name,
            local_date=intent.local_date,
            started_at=intent.started_at,
            finished_at=intent.finished_at,
            entries=intent.entries,
            note=intent.note,
            plan_session_id=None if position is None else intent.plan_session_id,
            plan_session_position=position,
            takes_plan_turn=intent.takes_plan_turn and position is not None,
            created_at=now,
            updated_at=now,
            version=1,
        )

    def delete_workout(
        self, account_id: UUID, workout_id: UUID, request_id: str
    ) -> None:
        with self.factory(request_id) as unit:
            if not unit.workouts.delete_workout(account_id, workout_id):
                raise WorkoutNotFoundError("Workout not found")
            unit.commit()
        self._emit("workout_delete", request_id)

    # -------------------------------------------------------------------- days

    def _in_window(self, day: date, today: date) -> None:
        if type(day) is not date or abs((day - today).days) > CHOICE_WINDOW_DAYS:
            raise WorkoutValidationError("Invalid date")

    def change_days(
        self,
        account_id: UUID,
        changes: tuple[DayChange, ...],
        timezone: str,
        request_id: str,
    ) -> WorkoutOverview:
        """All changes together or none, for example "not today, but tomorrow"."""
        today = self._today(timezone)
        days = [change.local_date for change in changes]
        if not 1 <= len(changes) <= 7 or len(set(days)) != len(days):
            raise WorkoutValidationError("Invalid changes")
        for day in days:
            self._in_window(day, today)
        with self.factory(request_id) as unit:
            store = unit.workouts
            store.lock_account(account_id)
            plan = store.plan(account_id)
            if plan is None:
                raise WorkoutPlanNotFoundError("Plan not found")
            now = utc(self.clock())
            existing = {
                item.local_date: (item.kind, item.plan_session_id)
                for item in store.choices(account_id, min(days))
            }
            for change in changes:
                if change.kind is None:
                    store.delete_choice(account_id, change.local_date)
                    continue
                position = None
                if change.kind is DayChoiceKind.SKIPPED:
                    if change.plan_session_id is None:
                        raise WorkoutValidationError("A skip needs its session")
                    position = plan.position_of(change.plan_session_id)
                    if position is None:
                        raise WorkoutConflictError("The plan changed")
                elif change.plan_session_id is not None:
                    raise WorkoutValidationError("Only a skip has a session")
                if existing.get(change.local_date) == (
                    change.kind,
                    change.plan_session_id,
                ):
                    # Sent twice: when it was decided stays true, because turns follow it.
                    continue
                store.save_choice(
                    account_id,
                    DayChoice(
                        change.local_date,
                        DayChoiceKind(change.kind),
                        change.plan_session_id,
                        position,
                        now,
                    ),
                )
            result = self._overview(unit, account_id, today)
            unit.commit()
        self._emit("workout_days_change", request_id)
        return result

    def save_rest_note(
        self,
        account_id: UUID,
        day: date,
        feeling: RestFeeling | None,
        note: str | None,
        timezone: str,
        request_id: str,
    ) -> WorkoutOverview:
        """An empty note without a feeling removes it."""
        today = self._today(timezone)
        self._in_window(day, today)
        if day > today:
            raise WorkoutValidationError("Invalid date")
        note = clean_note(note)
        with self.factory(request_id) as unit:
            unit.workouts.lock_account(account_id)
            if feeling is None and note is None:
                unit.workouts.delete_rest_note(account_id, day)
            else:
                unit.workouts.save_rest_note(
                    account_id,
                    RestNote(
                        day, None if feeling is None else RestFeeling(feeling), note
                    ),
                )
            result = self._overview(unit, account_id, today)
            unit.commit()
        self._emit("workout_rest_note_save", request_id)
        return result

    def save_day_setup(
        self,
        account_id: UUID,
        day: date,
        intent: DaySetupIntent,
        timezone: str,
        request_id: str,
    ) -> WorkoutOverview:
        """Replaces what was prepared for this day. An empty one removes it."""
        intent = intent.normalized()
        today = self._today(timezone)
        if type(day) is not date or not today <= day <= today + timedelta(
            days=SETUP_WINDOW_DAYS
        ):
            raise WorkoutValidationError("Invalid date")
        with self.factory(request_id) as unit:
            store = unit.workouts
            store.lock_account(account_id)
            if intent.is_empty:
                store.delete_day_setup(account_id, day)
            else:
                plan = store.plan(account_id)
                if plan is None:
                    raise WorkoutPlanNotFoundError("Plan not found")
                if (
                    intent.plan_session_id is not None
                    and plan.position_of(intent.plan_session_id) is None
                ):
                    raise WorkoutConflictError("The plan changed")
                store.save_day_setup(
                    account_id,
                    DaySetup(
                        day,
                        intent.plan_session_id,
                        intent.start_time,
                        intent.exercises,
                        utc(self.clock()),
                    ),
                )
            result = self._overview(unit, account_id, today)
            unit.commit()
        self._emit("workout_day_setup_save", request_id)
        return result

    # -------------------------------------------------------------------- next time

    def save_next_target(
        self,
        account_id: UUID,
        key: str,
        target_amount: int,
        load_grams: int | None,
        timezone: str,
        request_id: str,
    ) -> WorkoutOverview:
        key = exercise_key(key)
        whole(target_amount, 1, max(AMOUNT_LIMITS.values()))
        if load_grams is not None:
            whole(load_grams, 0, MAX_LOAD_GRAMS)
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            store = unit.workouts
            store.lock_account(account_id)
            existing = store.next_targets(account_id)
            if len(existing) >= MAX_NEXT_TARGETS and key not in {
                item.exercise_key for item in existing
            }:
                # The oldest one was used or forgotten long ago.
                oldest = min(existing, key=lambda item: item.set_at)
                store.delete_next_target(account_id, oldest.exercise_key)
            store.save_next_target(
                account_id,
                NextTarget(key, target_amount, load_grams, utc(self.clock())),
            )
            result = self._overview(unit, account_id, today)
            unit.commit()
        self._emit("workout_next_target_save", request_id)
        return result

    def delete_next_target(
        self, account_id: UUID, key: str, timezone: str, request_id: str
    ) -> WorkoutOverview:
        key = exercise_key(key)
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            unit.workouts.lock_account(account_id)
            unit.workouts.delete_next_target(account_id, key)
            result = self._overview(unit, account_id, today)
            unit.commit()
        self._emit("workout_next_target_delete", request_id)
        return result
