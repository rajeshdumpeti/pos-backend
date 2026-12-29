"""Water use cases. Every operation is scoped to the authenticated account."""

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from app.domain.planning import PlanValidationError, timezone_info, utc
from app.domain.water import (
    MAX_CORRECTION_DAYS,
    WaterDay,
    WaterDayClosedError,
    WaterValidationError,
    WaterView,
    clean_glasses,
    history_start,
    view_water,
)


class WaterRepository(Protocol):
    def days(self, account_id: UUID, start: date, end: date) -> list[WaterDay]: ...
    def has_days_before(self, account_id: UUID, day: date) -> bool: ...
    def save(self, account_id: UUID, day: WaterDay, now: datetime) -> None: ...
    def clear(self, account_id: UUID, day: date) -> None: ...


class WaterUnitOfWork(Protocol):
    @property
    def water(self) -> WaterRepository: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...
    def commit(self) -> None: ...


class WaterDiagnostic(Protocol):
    def emit(self, operation: str, request_id: str) -> None: ...


class WaterService:
    def __init__(
        self,
        unit_of_work: Callable[[str], WaterUnitOfWork],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        diagnostic: WaterDiagnostic | None = None,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._diagnostic = diagnostic

    def get(self, account_id: UUID, timezone: str, request_id: str) -> WaterView:
        today = _local_today(self._clock(), timezone)
        with self._unit_of_work(request_id) as work:
            return self._view(work, account_id, today)

    def set_day(
        self,
        account_id: UUID,
        day: date,
        glasses: Iterable[int],
        timezone: str,
        request_id: str,
        *,
        is_correction: bool = False,
    ) -> WaterView:
        """Replace today's glasses. Repeating the same request changes nothing.

        A tap that arrives after midnight must not change yesterday by accident, so a past day
        changes only when the person really corrects it.
        """
        now = utc(self._clock())
        today = _local_today(now, timezone)
        wanted = clean_glasses(glasses)
        oldest = today - timedelta(days=MAX_CORRECTION_DAYS if is_correction else 0)
        if not oldest <= day <= today:
            raise WaterDayClosedError("Only today can change")
        with self._unit_of_work(request_id) as work:
            if wanted:
                work.water.save(account_id, WaterDay(day, wanted), now)
            else:
                work.water.clear(account_id, day)
            view = self._view(work, account_id, today)
            work.commit()
        if self._diagnostic is not None:
            self._diagnostic.emit("water_day_set", request_id)
        return view

    @staticmethod
    def _view(work: WaterUnitOfWork, account_id: UUID, today: date) -> WaterView:
        return view_water(
            today,
            work.water.days(account_id, history_start(today), today),
            has_history=work.water.has_days_before(account_id, today),
        )


def _local_today(now: datetime, timezone: str) -> date:
    try:
        return utc(now).astimezone(timezone_info(timezone)).date()
    except PlanValidationError:
        raise WaterValidationError("Invalid timezone") from None
