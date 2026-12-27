"""Programs use cases. Every operation is scoped to the authenticated account."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
import re
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID, uuid4

from app.domain.planning import PlanValidationError, timezone_info, utc
from app.domain.programs import (
    MAX_START_AHEAD_DAYS,
    Habit,
    HabitIntent,
    Mood,
    Pause,
    Program,
    ProgramAlreadyActiveError,
    ProgramConflictError,
    ProgramDay,
    ProgramIdempotencyConflictError,
    ProgramIntent,
    ProgramNotFoundError,
    ProgramStateError,
    ProgramStatus,
    ProgramValidationError,
    WeekResult,
    WeekSummary,
    clean_text,
    clean_time,
    normalized_habits,
    summarize_week,
)

PAST_LIMIT = 20
FOOD_NOTE_LIMIT = 500


class ProgramRepository(Protocol):
    def lock_account(self, account_id: UUID) -> None: ...
    def get(
        self, account_id: UUID, program_id: UUID, *, lock: bool = False
    ) -> Program | None: ...
    def open_program(self, account_id: UUID) -> Program | None: ...
    def recent_closed(self, account_id: UUID, limit: int) -> list[Program]: ...
    def created_with(
        self, account_id: UUID, key_digest: str
    ) -> tuple[str, UUID] | None: ...
    def add(self, program: Program, key_digest: str, request_hash: str) -> None: ...
    def save(self, program: Program, expected_version: int) -> bool: ...
    def save_day(self, program_id: UUID, day: ProgramDay) -> None: ...
    def delete_day(self, program_id: UUID, day: date) -> None: ...
    def delete(self, account_id: UUID, program_id: UUID) -> bool: ...


class ProgramUnitOfWork(Protocol):
    @property
    def programs(self) -> ProgramRepository: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...
    def commit(self) -> None: ...


class ProgramDiagnostic(Protocol):
    def emit(self, operation: str, request_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class HabitEdit:
    """A habit in an edit. Without an ID it is new."""

    id: UUID | None
    intent: HabitIntent


@dataclass(frozen=True, slots=True)
class ProgramEdit:
    name: str
    check_in_time: time | None
    habits: tuple[HabitEdit, ...]


UNSET = object()


@dataclass(frozen=True, slots=True)
class DayLog:
    """Only what is given changes. ``None`` clears a mark, the note or the mood."""

    marks: tuple[tuple[UUID, bool | None], ...] = ()
    food_note: object = UNSET
    mood: object = UNSET
    is_check_in: bool = False


@dataclass(frozen=True, slots=True)
class ProgramView:
    program: Program
    today: date
    status: ProgramStatus
    current_week: WeekSummary
    weeks: tuple[tuple[int, WeekResult], ...]

    @property
    def loggable(self) -> tuple[ProgramDay, ...]:
        """Yesterday then today, each only when it may be logged."""
        return tuple(
            self.program.day_on(day) or self.program.blank_day(day)
            for day in (self.today - timedelta(days=1), self.today)
            if self.program.can_log(day, self.today)
        )


@dataclass(frozen=True, slots=True)
class PastProgram:
    program: Program
    status: ProgramStatus
    weeks_completed: int
    average_score: Decimal | None


@dataclass(frozen=True, slots=True)
class ProgramsOverview:
    today: date
    current: ProgramView | None
    past: tuple[PastProgram, ...]


def local_today(now: datetime, timezone: str) -> date:
    try:
        return utc(now).astimezone(timezone_info(timezone)).date()
    except PlanValidationError:
        raise ProgramValidationError("Invalid timezone") from None


def view_program(program: Program, today: date) -> ProgramView:
    reference = min(max(today, program.start_date), program.end_date)
    if program.ended_on is not None:
        reference = min(reference, max(program.ended_on, program.start_date))
    current = program.week_of(reference)
    summaries = [
        summarize_week(program, number, today)
        for number in range(1, program.length_weeks + 1)
    ]
    return ProgramView(
        program,
        today,
        program.status_on(today),
        summaries[current - 1],
        tuple((summary.number, summary.result) for summary in summaries),
    )


def _past(program: Program, today: date) -> PastProgram:
    results = [
        summarize_week(program, number, today).result
        for number in range(1, program.length_weeks + 1)
    ]
    scores = [
        day.score
        for day in program.days
        if program.contains(day.local_date) and not program.is_paused_on(day.local_date)
    ]
    return PastProgram(
        program,
        program.status_on(today),
        sum(result is WeekResult.COMPLETED for result in results),
        round(Decimal(sum(scores)) / len(scores), 1) if scores else None,
    )


class ProgramService:
    def __init__(
        self,
        factory: Callable[[str], ProgramUnitOfWork],
        *,
        clock: Callable[[], datetime] | None = None,
        diagnostic: ProgramDiagnostic | None = None,
    ) -> None:
        self.factory = factory
        self.clock = clock or (lambda: datetime.now(UTC))
        self.diagnostic = diagnostic

    def _emit(self, operation: str, request_id: str) -> None:
        if self.diagnostic:
            self.diagnostic.emit(operation, request_id)

    def _today(self, timezone: str) -> date:
        return local_today(self.clock(), timezone)

    @staticmethod
    def _get(
        unit: ProgramUnitOfWork, account_id: UUID, program_id: UUID, *, lock: bool
    ) -> Program:
        program = unit.programs.get(account_id, program_id, lock=lock)
        if program is None:
            raise ProgramNotFoundError("Program not found")
        return program

    # ------------------------------------------------------------------ reads

    def overview(
        self, account_id: UUID, timezone: str, request_id: str
    ) -> ProgramsOverview:
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            opened = unit.programs.open_program(account_id)
            past = unit.programs.recent_closed(account_id, PAST_LIMIT)
        current = opened if opened and opened.is_current_on(today) else None
        if opened and current is None:
            past = [opened, *past][:PAST_LIMIT]
        return ProgramsOverview(
            today,
            None if current is None else view_program(current, today),
            tuple(_past(program, today) for program in past),
        )

    def get(
        self, account_id: UUID, program_id: UUID, timezone: str, request_id: str
    ) -> ProgramView:
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            return view_program(
                self._get(unit, account_id, program_id, lock=False), today
            )

    def week(
        self,
        account_id: UUID,
        program_id: UUID,
        number: int,
        timezone: str,
        request_id: str,
    ) -> WeekSummary:
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            program = self._get(unit, account_id, program_id, lock=False)
        if not 1 <= number <= program.length_weeks:
            raise ProgramNotFoundError("Week not found")
        return summarize_week(program, number, today)

    # ------------------------------------------------------------------ changes

    def create(
        self,
        account_id: UUID,
        intent: ProgramIntent,
        timezone: str,
        key: str,
        request_id: str,
    ) -> ProgramView:
        if not isinstance(key, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", key
        ):
            raise ProgramValidationError("Invalid idempotency key")
        intent = intent.normalized()
        today = self._today(timezone)
        key_digest = sha256(key.encode()).hexdigest()
        request_hash = sha256(repr(intent).encode()).hexdigest()
        with self.factory(request_id) as unit:
            # One creation at a time per account, so the checks below cannot race.
            unit.programs.lock_account(account_id)
            earlier = unit.programs.created_with(account_id, key_digest)
            if earlier:
                if earlier[0] != request_hash:
                    raise ProgramIdempotencyConflictError("Idempotency conflict")
                return view_program(
                    self._get(unit, account_id, earlier[1], lock=False), today
                )
            if (
                not today
                <= intent.start_date
                <= today + timedelta(days=MAX_START_AHEAD_DAYS)
            ):
                raise ProgramValidationError("Invalid start")
            now = utc(self.clock())
            opened = unit.programs.open_program(account_id)
            if opened is not None:
                if opened.status_on(today) is not ProgramStatus.FINISHED:
                    raise ProgramAlreadyActiveError("A program is already active")
                self._save(unit, replace(opened, is_closed=True), now)
            program = Program(
                id=uuid4(),
                user_account_id=account_id,
                name=intent.name,
                template_code=intent.template_code,
                start_date=intent.start_date,
                length_weeks=intent.length_weeks,
                check_in_time=intent.check_in_time,
                ended_on=None,
                is_closed=False,
                habits=tuple(
                    Habit(uuid4(), habit, position)
                    for position, habit in enumerate(intent.habits)
                ),
                pauses=(),
                created_at=now,
                updated_at=now,
                version=1,
            )
            unit.programs.add(program, key_digest, request_hash)
            unit.commit()
        self._emit("program_create", request_id)
        return view_program(program, today)

    @staticmethod
    def _save(unit: ProgramUnitOfWork, program: Program, now: datetime) -> Program:
        saved = replace(program, updated_at=now, version=program.version + 1)
        if not unit.programs.save(saved, program.version):
            raise ProgramConflictError("Program version conflicts")
        return saved

    @staticmethod
    def _store_day(unit: ProgramUnitOfWork, program: Program, day: date) -> None:
        record = program.day_on(day)
        if record is None:
            unit.programs.delete_day(program.id, day)
        else:
            unit.programs.save_day(program.id, record)

    def _change(
        self,
        operation: str,
        account_id: UUID,
        program_id: UUID,
        expected_version: int,
        timezone: str,
        request_id: str,
        change: Callable[[Program, date], Program],
    ) -> ProgramView:
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            current = self._get(unit, account_id, program_id, lock=True)
            if current.version != expected_version:
                raise ProgramConflictError("Program version conflicts")
            if current.is_closed or current.status_on(today) is ProgramStatus.FINISHED:
                raise ProgramStateError("Program is over")
            program = self._save(unit, change(current, today), utc(self.clock()))
            # After the habits: a day can only point at habits that exist.
            if program.day_on(today) != current.day_on(today):
                self._store_day(unit, program, today)
            unit.commit()
        self._emit(operation, request_id)
        return view_program(program, today)

    def edit(
        self,
        account_id: UUID,
        program_id: UUID,
        expected_version: int,
        edit: ProgramEdit,
        timezone: str,
        request_id: str,
    ) -> ProgramView:
        def change(current: Program, today: date) -> Program:
            intents = normalized_habits(
                tuple(item.intent for item in edit.habits), current.length_weeks
            )
            known = {habit.id for habit in current.active_habits}
            kept = [item.id for item in edit.habits if item.id is not None]
            if len(set(kept)) != len(kept) or not set(kept) <= known:
                raise ProgramValidationError("Unknown habit")
            active = tuple(
                Habit(item.id or uuid4(), intent, position)
                for position, (item, intent) in enumerate(zip(edit.habits, intents))
            )
            removed = tuple(
                replace(habit, is_removed=True, position=len(active) + offset)
                for offset, habit in enumerate(
                    habit for habit in current.habits if habit.id not in set(kept)
                )
            )
            program = replace(
                current,
                name=clean_text(edit.name, 60),
                check_in_time=clean_time(edit.check_in_time),
                habits=active + removed,
            )
            # Only today follows the edit. Earlier days keep the habits they were logged with.
            record = program.day_on(today)
            if record is None:
                return program
            fresh = program.resnapshot(record)
            return _with_day(program, today, None if fresh.is_empty else fresh)

        return self._change(
            "program_edit",
            account_id,
            program_id,
            expected_version,
            timezone,
            request_id,
            change,
        )

    def pause(
        self,
        account_id: UUID,
        program_id: UUID,
        expected_version: int,
        timezone: str,
        request_id: str,
    ) -> ProgramView:
        def change(current: Program, today: date) -> Program:
            if current.status_on(today) is not ProgramStatus.ACTIVE:
                raise ProgramStateError("Only a running program can be paused")
            return replace(current, pauses=(*current.pauses, Pause(uuid4(), today)))

        return self._change(
            "program_pause",
            account_id,
            program_id,
            expected_version,
            timezone,
            request_id,
            change,
        )

    def resume(
        self,
        account_id: UUID,
        program_id: UUID,
        expected_version: int,
        timezone: str,
        request_id: str,
    ) -> ProgramView:
        def change(current: Program, today: date) -> Program:
            opened = next((p for p in current.pauses if p.end_date is None), None)
            if opened is None:
                raise ProgramStateError("Program is not paused")
            others = tuple(p for p in current.pauses if p.id != opened.id)
            yesterday = today - timedelta(days=1)
            # Paused and resumed on the same day: that day was never lost.
            if yesterday < opened.start_date:
                return replace(current, pauses=others)
            return replace(
                current, pauses=(*others, replace(opened, end_date=yesterday))
            )

        return self._change(
            "program_resume",
            account_id,
            program_id,
            expected_version,
            timezone,
            request_id,
            change,
        )

    def end(
        self,
        account_id: UUID,
        program_id: UUID,
        expected_version: int,
        timezone: str,
        request_id: str,
    ) -> ProgramView:
        def change(current: Program, today: date) -> Program:
            return replace(current, ended_on=today, is_closed=True)

        return self._change(
            "program_end",
            account_id,
            program_id,
            expected_version,
            timezone,
            request_id,
            change,
        )

    def delete(self, account_id: UUID, program_id: UUID, request_id: str) -> None:
        with self.factory(request_id) as unit:
            if not unit.programs.delete(account_id, program_id):
                raise ProgramNotFoundError("Program not found")
            unit.commit()
        self._emit("program_delete", request_id)

    def log_day(
        self,
        account_id: UUID,
        program_id: UUID,
        day: date,
        log: DayLog,
        timezone: str,
        request_id: str,
    ) -> ProgramView:
        today = self._today(timezone)
        with self.factory(request_id) as unit:
            program = self._get(unit, account_id, program_id, lock=True)
            if not program.can_log(day, today):
                raise ProgramStateError("This day cannot be logged")
            record = program.day_on(day) or program.blank_day(day)
            marks = dict(log.marks)
            if len(marks) != len(log.marks) or not set(marks) <= {
                entry.habit_id for entry in record.entries
            }:
                raise ProgramValidationError("Unknown habit")
            record = replace(
                record,
                entries=tuple(
                    replace(entry, is_done=marks.get(entry.habit_id, entry.is_done))
                    for entry in record.entries
                ),
            )
            if log.food_note is not UNSET:
                note = log.food_note
                record = replace(
                    record,
                    food_note=(
                        None
                        if note is None or (isinstance(note, str) and not note.strip())
                        else clean_text(note, FOOD_NOTE_LIMIT, allow_newlines=True)
                    ),
                )
            if log.mood is not UNSET:
                record = replace(
                    record, mood=None if log.mood is None else Mood(log.mood)
                )
            if log.is_check_in:
                record = replace(
                    record,
                    checked_in_at=record.checked_in_at or utc(self.clock()),
                )
            program = _with_day(program, day, None if record.is_empty else record)
            self._store_day(unit, program, day)
            unit.commit()
        self._emit("program_day_log", request_id)
        return view_program(program, today)


def _with_day(program: Program, day: date, record: ProgramDay | None) -> Program:
    others = [item for item in program.days if item.local_date != day]
    if record is not None:
        others.append(record)
    return replace(
        program, days=tuple(sorted(others, key=lambda item: item.local_date))
    )
