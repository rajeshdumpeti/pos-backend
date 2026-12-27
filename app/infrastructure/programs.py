"""PostgreSQL Programs repository, Unit of Work and composition."""

import logging
from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from typing import Never
from uuid import UUID, uuid4

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.application.programs import ProgramService
from app.domain.programs import (
    ALL_WEEKDAYS,
    DayEntry,
    Habit,
    HabitIntent,
    HabitKind,
    HabitTarget,
    HabitUnit,
    Mood,
    Pause,
    Program,
    ProgramDay,
    ProgramUnavailableError,
    TargetKind,
    TemplateCode,
)
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_session_factory
from app.infrastructure.database_diagnostics import (
    log_database_failure,
    raise_safe_database_error,
)
from app.infrastructure.onboarding import SqlAlchemyOnboardingUnitOfWork
from app.infrastructure.program_models import (
    ProgramDayEntryModel,
    ProgramDayModel,
    ProgramHabitModel,
    ProgramHabitTargetModel,
    ProgramModel,
    ProgramPauseModel,
)

LOGGER = logging.getLogger("pos.programs.persistence")


def _mask(weekdays: tuple[int, ...]) -> int:
    return sum(1 << (day - 1) for day in weekdays)


def _weekdays(mask: int) -> tuple[int, ...]:
    return tuple(day for day in ALL_WEEKDAYS if mask & (1 << (day - 1)))


class SqlAlchemyProgramRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def lock_account(self, account_id: UUID) -> None:
        self._session.execute(
            select(UserAccountModel.id)
            .where(UserAccountModel.id == account_id)
            .with_for_update()
        )

    def get(
        self, account_id: UUID, program_id: UUID, *, lock: bool = False
    ) -> Program | None:
        query = select(ProgramModel).where(
            ProgramModel.user_account_id == account_id, ProgramModel.id == program_id
        )
        if lock:
            query = query.with_for_update()
        model = self._session.scalar(query)
        return None if model is None else self._load([model])[0]

    def open_program(self, account_id: UUID) -> Program | None:
        model = self._session.scalar(
            select(ProgramModel).where(
                ProgramModel.user_account_id == account_id,
                ProgramModel.is_closed.is_(False),
            )
        )
        return None if model is None else self._load([model])[0]

    def recent_closed(self, account_id: UUID, limit: int) -> list[Program]:
        return self._load(
            self._session.scalars(
                select(ProgramModel)
                .where(
                    ProgramModel.user_account_id == account_id,
                    ProgramModel.is_closed.is_(True),
                )
                .order_by(
                    ProgramModel.start_date.desc(), ProgramModel.created_at.desc()
                )
                .limit(limit)
            ).all()
        )

    def created_with(
        self, account_id: UUID, key_digest: str
    ) -> tuple[str, UUID] | None:
        row = self._session.execute(
            select(ProgramModel.creation_request_hash, ProgramModel.id).where(
                ProgramModel.user_account_id == account_id,
                ProgramModel.creation_key_digest == key_digest,
            )
        ).one_or_none()
        return None if row is None else (row[0], row[1])

    def _load(self, models: Sequence[ProgramModel]) -> list[Program]:
        """A fixed number of queries, however many programs, habits or days there are."""
        if not models:
            return []
        ids = [model.id for model in models]
        habits: dict[UUID, list[ProgramHabitModel]] = defaultdict(list)
        for habit in self._session.scalars(
            select(ProgramHabitModel)
            .where(ProgramHabitModel.program_id.in_(ids))
            .order_by(ProgramHabitModel.position, ProgramHabitModel.id)
        ):
            habits[habit.program_id].append(habit)
        targets: dict[UUID, list[HabitTarget]] = defaultdict(list)
        for target in self._session.scalars(
            select(ProgramHabitTargetModel)
            .join(
                ProgramHabitModel,
                ProgramHabitModel.id == ProgramHabitTargetModel.program_habit_id,
            )
            .where(ProgramHabitModel.program_id.in_(ids))
            .order_by(ProgramHabitTargetModel.from_week)
        ):
            targets[target.program_habit_id].append(
                HabitTarget(target.from_week, target.target_amount, target.target_time)
            )
        pauses: dict[UUID, list[Pause]] = defaultdict(list)
        for pause in self._session.scalars(
            select(ProgramPauseModel)
            .where(ProgramPauseModel.program_id.in_(ids))
            .order_by(ProgramPauseModel.start_date, ProgramPauseModel.id)
        ):
            pauses[pause.program_id].append(
                Pause(pause.id, pause.start_date, pause.end_date)
            )
        entries: dict[UUID, list[DayEntry]] = defaultdict(list)
        for entry in self._session.scalars(
            select(ProgramDayEntryModel)
            .join(
                ProgramDayModel,
                ProgramDayModel.id == ProgramDayEntryModel.program_day_id,
            )
            .join(
                ProgramHabitModel,
                ProgramHabitModel.id == ProgramDayEntryModel.program_habit_id,
            )
            .where(ProgramDayModel.program_id.in_(ids))
            .order_by(ProgramHabitModel.position, ProgramHabitModel.id)
        ):
            entries[entry.program_day_id].append(
                DayEntry(
                    entry.program_habit_id,
                    entry.points,
                    entry.is_rest_day,
                    entry.is_done,
                )
            )
        days: dict[UUID, list[ProgramDay]] = defaultdict(list)
        for day in self._session.scalars(
            select(ProgramDayModel)
            .where(ProgramDayModel.program_id.in_(ids))
            .order_by(ProgramDayModel.local_date)
        ):
            days[day.program_id].append(
                ProgramDay(
                    day.local_date,
                    tuple(entries[day.id]),
                    day.food_note,
                    None if day.mood is None else Mood(day.mood),
                    day.checked_in_at,
                )
            )
        return [
            Program(
                id=model.id,
                user_account_id=model.user_account_id,
                name=model.name,
                template_code=TemplateCode(model.template_code),
                start_date=model.start_date,
                length_weeks=model.length_weeks,
                check_in_time=model.check_in_time,
                ended_on=model.ended_on,
                is_closed=model.is_closed,
                habits=tuple(
                    Habit(
                        habit.id,
                        HabitIntent(
                            name=habit.name,
                            kind=HabitKind(habit.habit_kind),
                            target_kind=TargetKind(habit.target_kind),
                            points=habit.points,
                            unit=(
                                None
                                if habit.target_unit is None
                                else HabitUnit(habit.target_unit)
                            ),
                            targets=tuple(targets[habit.id]),
                            weekdays=_weekdays(habit.weekday_mask),
                            reminder_time=habit.reminder_time,
                        ),
                        habit.position,
                        habit.is_removed,
                    )
                    for habit in habits[model.id]
                ),
                pauses=tuple(pauses[model.id]),
                created_at=model.created_at,
                updated_at=model.updated_at,
                version=model.version,
                days=tuple(days[model.id]),
            )
            for model in models
        ]

    @staticmethod
    def _values(program: Program) -> dict:
        return {
            "name": program.name,
            "template_code": program.template_code.value,
            "start_date": program.start_date,
            "length_weeks": program.length_weeks,
            "check_in_time": program.check_in_time,
            "ended_on": program.ended_on,
            "is_closed": program.is_closed,
            "created_at": program.created_at,
            "updated_at": program.updated_at,
            "version": program.version,
        }

    @staticmethod
    def _habit_values(habit: Habit) -> dict:
        intent = habit.intent
        return {
            "position": habit.position,
            "name": intent.name,
            "habit_kind": intent.kind.value,
            "target_kind": intent.target_kind.value,
            "target_unit": None if intent.unit is None else intent.unit.value,
            "points": intent.points,
            "weekday_mask": _mask(intent.weekdays),
            "reminder_time": intent.reminder_time,
            "is_removed": habit.is_removed,
        }

    def add(self, program: Program, key_digest: str, request_hash: str) -> None:
        self._session.add(
            ProgramModel(
                id=program.id,
                user_account_id=program.user_account_id,
                creation_key_digest=key_digest,
                creation_request_hash=request_hash,
                **self._values(program),
            )
        )
        self._session.flush()
        self._store_habits(program, known=set())

    def _store_habits(self, program: Program, known: set[UUID]) -> None:
        for habit in program.habits:
            values = self._habit_values(habit)
            if habit.id in known:
                self._session.execute(
                    update(ProgramHabitModel)
                    .where(ProgramHabitModel.id == habit.id)
                    .values(**values)
                    .execution_options(synchronize_session=False)
                )
            else:
                self._session.add(
                    ProgramHabitModel(id=habit.id, program_id=program.id, **values)
                )
        self._session.flush()
        self._session.execute(
            delete(ProgramHabitTargetModel)
            .where(
                ProgramHabitTargetModel.program_habit_id.in_(
                    [habit.id for habit in program.habits]
                )
            )
            .execution_options(synchronize_session=False)
        )
        self._session.add_all(
            ProgramHabitTargetModel(
                id=uuid4(),
                program_habit_id=habit.id,
                from_week=target.from_week,
                target_amount=target.amount,
                target_time=target.at,
            )
            for habit in program.habits
            for target in habit.intent.targets
        )
        self._session.flush()

    def save(self, program: Program, expected_version: int) -> bool:
        result = self._session.execute(
            update(ProgramModel)
            .where(
                ProgramModel.user_account_id == program.user_account_id,
                ProgramModel.id == program.id,
                ProgramModel.version == expected_version,
            )
            .values(**self._values(program))
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            return False
        known = set(
            self._session.scalars(
                select(ProgramHabitModel.id).where(
                    ProgramHabitModel.program_id == program.id
                )
            )
        )
        self._store_habits(program, known)
        self._session.execute(
            delete(ProgramPauseModel).where(ProgramPauseModel.program_id == program.id),
            execution_options={"synchronize_session": False},
        )
        if program.pauses:
            self._session.execute(
                insert(ProgramPauseModel.__table__),
                [
                    {
                        "id": pause.id,
                        "program_id": program.id,
                        "start_date": pause.start_date,
                        "end_date": pause.end_date,
                    }
                    for pause in program.pauses
                ],
            )
        return True

    def save_day(self, program_id: UUID, day: ProgramDay) -> None:
        """Rewrites one day. The caller holds the program's row lock."""
        self.delete_day(program_id, day.local_date)
        day_id = uuid4()
        self._session.add(
            ProgramDayModel(
                id=day_id,
                program_id=program_id,
                local_date=day.local_date,
                food_note=day.food_note,
                mood=None if day.mood is None else day.mood.value,
                checked_in_at=day.checked_in_at,
            )
        )
        self._session.flush()
        self._session.add_all(
            ProgramDayEntryModel(
                id=uuid4(),
                program_day_id=day_id,
                program_habit_id=entry.habit_id,
                points=entry.points,
                is_rest_day=entry.is_rest_day,
                is_done=entry.is_done,
            )
            for entry in day.entries
        )
        self._session.flush()

    def delete_day(self, program_id: UUID, day: date) -> None:
        self._session.execute(
            delete(ProgramDayModel)
            .where(
                ProgramDayModel.program_id == program_id,
                ProgramDayModel.local_date == day,
            )
            .execution_options(synchronize_session=False)
        )

    def delete(self, account_id: UUID, program_id: UUID) -> bool:
        result = self._session.execute(
            delete(ProgramModel)
            .where(
                ProgramModel.user_account_id == account_id,
                ProgramModel.id == program_id,
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1


class SqlAlchemyProgramUnitOfWork(SqlAlchemyOnboardingUnitOfWork):
    @property
    def programs(self) -> SqlAlchemyProgramRepository:
        return SqlAlchemyProgramRepository(self._require())

    def _raise(self, operation: str, error: SQLAlchemyError) -> Never:
        log_database_failure(
            LOGGER,
            operation="programs_transaction",
            category="unavailable",
            request_id=self._request_id,
        )
        raise_safe_database_error(
            ProgramUnavailableError, "Programs persistence is unavailable", error
        )


class SafeProgramDiagnostic:
    """Codes only: never a name, note, mood, date or identifier."""

    OPERATIONS = frozenset(
        {
            "program_create",
            "program_edit",
            "program_pause",
            "program_resume",
            "program_end",
            "program_delete",
            "program_day_log",
        }
    )

    def emit(self, operation: str, request_id: str) -> None:
        if operation not in self.OPERATIONS:
            return
        try:
            LOGGER.info(
                "programs_operation_succeeded",
                extra={
                    "operation": operation,
                    "outcome": "succeeded",
                    "request_id": request_id if len(request_id) <= 64 else "redacted",
                },
            )
        except Exception:
            pass


def compose_programs(engine) -> ProgramService:
    factory = create_session_factory(engine)
    return ProgramService(
        lambda request_id: SqlAlchemyProgramUnitOfWork(factory, request_id=request_id),
        diagnostic=SafeProgramDiagnostic(),
    )
