"""In-memory Programs storage for tests; never selected by runtime composition."""

from copy import copy
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from uuid import uuid4

from app.application.programs import ProgramService
from app.domain.programs import (
    HabitIntent,
    HabitKind,
    HabitTarget,
    HabitUnit,
    ProgramIntent,
    ProgramUnavailableError,
    TargetKind,
    TemplateCode,
)

START = date(2027, 1, 2)
ZONE = "America/New_York"


class Clock:
    """Noon in New York on a chosen date."""

    def __init__(self, day=START):
        self.day = day

    def __call__(self):
        return datetime(self.day.year, self.day.month, self.day.day, 17, tzinfo=UTC)

    def forward(self, days=1):
        self.day += timedelta(days=days)


class Store:
    def __init__(self):
        self.programs, self.keys = {}, {}
        self.fail_commit = False


class Repository:
    def __init__(self, store):
        self.store = store

    def lock_account(self, account_id):
        pass

    def get(self, account_id, program_id, *, lock=False):
        program = self.store.programs.get(program_id)
        return program if program and program.user_account_id == account_id else None

    def _owned(self, account_id):
        return [
            p for p in self.store.programs.values() if p.user_account_id == account_id
        ]

    def open_program(self, account_id):
        return next((p for p in self._owned(account_id) if not p.is_closed), None)

    def recent_closed(self, account_id, limit):
        closed = [p for p in self._owned(account_id) if p.is_closed]
        return sorted(closed, key=lambda p: p.start_date, reverse=True)[:limit]

    def created_with(self, account_id, key_digest):
        return self.store.keys.get((account_id, key_digest))

    def add(self, program, key_digest, request_hash):
        self.store.programs[program.id] = program
        self.store.keys[program.user_account_id, key_digest] = (
            request_hash,
            program.id,
        )

    def save(self, program, expected_version):
        current = self.store.programs.get(program.id)
        if current is None or current.version != expected_version:
            return False
        # Days are stored apart, exactly like the real tables.
        self.store.programs[program.id] = replace(program, days=current.days)
        return True

    def _days(self, program_id, day, extra):
        program = self.store.programs[program_id]
        kept = [item for item in program.days if item.local_date != day]
        self.store.programs[program_id] = replace(
            program,
            days=tuple(sorted([*kept, *extra], key=lambda item: item.local_date)),
        )

    def save_day(self, program_id, day):
        self._days(program_id, day.local_date, [day])

    def delete_day(self, program_id, day):
        self._days(program_id, day, [])

    def delete(self, account_id, program_id):
        if self.get(account_id, program_id) is None:
            return False
        del self.store.programs[program_id]
        return True


class Unit:
    def __init__(self, store):
        self.store = store
        self.programs = Repository(store)
        self.committed = False

    def __enter__(self):
        self.before = copy(self.store.programs), copy(self.store.keys)
        return self

    def __exit__(self, *_):
        if not self.committed:
            self.store.programs, self.store.keys = self.before

    def commit(self):
        if self.store.fail_commit:
            raise ProgramUnavailableError("Commit failed")
        self.committed = True


def habit(name, points, **changes):
    values = {
        "kind": HabitKind.OTHER,
        "target_kind": TargetKind.NONE,
        **changes,
    }
    return HabitIntent(name=name, points=points, **values)


def habits():
    """Sleep 2, workout 4 (Monday to Friday), walk 3 growing by week, read 1."""
    return (
        habit(
            "Sleep on time",
            2,
            kind=HabitKind.SLEEP,
            target_kind=TargetKind.TIME,
            targets=(HabitTarget(1, at=time(23)),),
        ),
        habit("Workout", 4, kind=HabitKind.WORKOUT, weekdays=(1, 2, 3, 4, 5)),
        habit(
            "Walk",
            3,
            kind=HabitKind.WALK,
            target_kind=TargetKind.AMOUNT,
            unit=HabitUnit.MINUTES,
            targets=(HabitTarget(1, 20), HabitTarget(2, 30)),
            reminder_time=time(7, 35),
        ),
        habit("Read", 1, kind=HabitKind.READ),
    )


def intent(**changes):
    return replace(
        ProgramIntent(
            name="Reset",
            template_code=TemplateCode.FITNESS_RESET,
            start_date=START,
            length_weeks=2,
            check_in_time=time(21, 30),
            habits=habits(),
        ),
        **changes,
    )


def fixture(day=START):
    store, clock = Store(), Clock(day)
    return uuid4(), store, clock, ProgramService(lambda _: Unit(store), clock=clock)
