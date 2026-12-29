"""Water rules. Eight glasses a day. Only today can change, unless a past day is corrected."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

GLASS_COUNT = 8
HISTORY_DAYS = 7
MAX_CORRECTION_DAYS = 31


class WaterError(RuntimeError):
    pass


class WaterValidationError(WaterError):
    pass


class WaterDayClosedError(WaterError):
    """The day asked for is not today for this person."""


class WaterUnavailableError(WaterError):
    pass


class WaterDisabledError(WaterError):
    """The off switch: Water is not turned on for this server."""


@dataclass(frozen=True, slots=True)
class WaterDay:
    local_date: date
    glasses: frozenset[int]


@dataclass(frozen=True, slots=True)
class WaterView:
    today: date
    glasses: tuple[int, ...]
    # Oldest first. The last one is today.
    days: tuple[tuple[date, int], ...]
    has_history: bool


def clean_glasses(values: Iterable[int]) -> frozenset[int]:
    glasses = list(values)
    if len(set(glasses)) != len(glasses) or any(
        not 1 <= glass <= GLASS_COUNT for glass in glasses
    ):
        raise WaterValidationError("Glasses are numbered 1 to 8, each at most once")
    return frozenset(glasses)


def history_start(today: date) -> date:
    return today - timedelta(days=HISTORY_DAYS - 1)


def view_water(
    today: date, days: Iterable[WaterDay], *, has_history: bool
) -> WaterView:
    by_date = {day.local_date: day.glasses for day in days}
    start = history_start(today)
    dates = [start + timedelta(days=offset) for offset in range(HISTORY_DAYS)]
    return WaterView(
        today,
        tuple(sorted(by_date.get(today, frozenset()))),
        tuple((day, len(by_date.get(day, frozenset()))) for day in dates),
        has_history,
    )
