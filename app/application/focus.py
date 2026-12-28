"""Focus use cases. Every operation is scoped to the authenticated account."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from app.domain.focus import (
    MAX_BACKDATE_DAYS,
    MAX_LISTED,
    MAX_ROUNDS_A_DAY,
    RECENT_TITLES,
    FocusConflictError,
    FocusDay,
    FocusIntent,
    FocusLimitError,
    FocusNotFoundError,
    FocusRound,
    FocusValidationError,
    FocusView,
    history_start,
    last_days,
)
from app.domain.planning import PlanValidationError, timezone_info, utc


class FocusRepository(Protocol):
    def lock_account(self, account_id: UUID) -> None: ...
    def round(self, account_id: UUID, round_id: UUID) -> FocusRound | None: ...
    def is_id_taken(self, round_id: UUID) -> bool: ...
    def owns_plan_item(self, account_id: UUID, item_id: UUID) -> bool: ...
    def count_on(self, account_id: UUID, day: date) -> int: ...
    def save(self, value: FocusRound) -> None: ...
    def delete(self, account_id: UUID, round_id: UUID) -> bool: ...
    def days(self, account_id: UUID, start: date, end: date) -> list[FocusDay]: ...
    def rounds_on(
        self, account_id: UUID, day: date, limit: int
    ) -> list[FocusRound]: ...
    def recent_titles(self, account_id: UUID, limit: int) -> list[str]: ...


class FocusUnitOfWork(Protocol):
    @property
    def focus(self) -> FocusRepository: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...
    def commit(self) -> None: ...


class FocusDiagnostic(Protocol):
    def emit(self, operation: str, request_id: str) -> None: ...


class FocusService:
    def __init__(
        self,
        unit_of_work: Callable[[str], FocusUnitOfWork],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        diagnostic: FocusDiagnostic | None = None,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._diagnostic = diagnostic

    def get(self, account_id: UUID, timezone: str, request_id: str) -> FocusView:
        today = self._today(timezone)
        with self._unit_of_work(request_id) as work:
            return self._view(work, account_id, today)

    def save(
        self,
        account_id: UUID,
        round_id: UUID,
        intent: FocusIntent,
        timezone: str,
        request_id: str,
    ) -> FocusView:
        """Saves a finished round under the ID the phone gave it, or corrects it.

        The answer may get lost, so the same round may be sent again and is stored once.
        """
        intent = intent.normalized()
        today = self._today(timezone)
        # One day ahead is allowed: a wrong phone clock must not cost someone their time.
        if (
            not today - timedelta(days=MAX_BACKDATE_DAYS)
            <= intent.local_date
            <= today + timedelta(days=1)
        ):
            raise FocusValidationError("Invalid date")
        with self._unit_of_work(request_id) as work:
            store = work.focus
            # One change at a time per account, so the checks below cannot race.
            store.lock_account(account_id)
            if intent.plan_item_id is not None and not store.owns_plan_item(
                account_id, intent.plan_item_id
            ):
                # The task was deleted meanwhile. The time still counts.
                intent = replace(intent, plan_item_id=None)
            current = store.round(account_id, round_id)
            now = utc(self._clock())
            if current is None:
                if store.is_id_taken(round_id):
                    raise FocusConflictError("Round conflicts")
                if store.count_on(account_id, intent.local_date) >= MAX_ROUNDS_A_DAY:
                    raise FocusLimitError("Too many rounds on this day")
                store.save(FocusRound(round_id, account_id, intent, now, now))
            elif current.intent != intent:
                store.save(
                    replace(
                        current,
                        intent=intent,
                        updated_at=max(now, current.created_at),
                    )
                )
            view = self._view(work, account_id, today)
            work.commit()
        self._emit("focus_round_save", request_id)
        return view

    def delete(
        self, account_id: UUID, round_id: UUID, timezone: str, request_id: str
    ) -> FocusView:
        today = self._today(timezone)
        with self._unit_of_work(request_id) as work:
            if not work.focus.delete(account_id, round_id):
                raise FocusNotFoundError("Round not found")
            view = self._view(work, account_id, today)
            work.commit()
        self._emit("focus_round_delete", request_id)
        return view

    @staticmethod
    def _view(work: FocusUnitOfWork, account_id: UUID, today: date) -> FocusView:
        store = work.focus
        return FocusView(
            today,
            last_days(today, store.days(account_id, history_start(today), today)),
            tuple(store.rounds_on(account_id, today, MAX_LISTED)),
            tuple(store.recent_titles(account_id, RECENT_TITLES)),
        )

    def _today(self, timezone: str) -> date:
        try:
            return utc(self._clock()).astimezone(timezone_info(timezone)).date()
        except PlanValidationError:
            raise FocusValidationError("Invalid timezone") from None

    def _emit(self, operation: str, request_id: str) -> None:
        if self._diagnostic is not None:
            self._diagnostic.emit(operation, request_id)
