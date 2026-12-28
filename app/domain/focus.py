"""Focus: how long someone really worked on something.

The server keeps finished rounds, nothing else. A running timer lives on the phone. Focus time says
how long, never how good, and it never marks a task as done.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
import unicodedata
from uuid import UUID

from app.domain.planning import PlanValidationError, utc

HISTORY_DAYS = 7
TITLE_LIMIT = 200
MIN_SECONDS = 60
MAX_SECONDS = 4 * 60 * 60
MAX_PLANNED_MINUTES = 240
MAX_ROUNDS_A_DAY = 100
MAX_LISTED = 50
RECENT_TITLES = 5
# A round can be saved a little later, for example when the signal is back.
MAX_BACKDATE_DAYS = 31
# Both ends are rounded by the phone.
ROUNDING_SECONDS = 2


class FocusError(RuntimeError):
    pass


class FocusValidationError(FocusError):
    pass


class FocusNotFoundError(FocusError):
    pass


class FocusConflictError(FocusError):
    """The ID already belongs to something else."""


class FocusLimitError(FocusError):
    """The day already has as many rounds as POS keeps."""


class FocusUnavailableError(FocusError):
    pass


class FocusDisabledError(FocusError):
    """The off switch: Focus is not turned on for this server."""


def clean_title(value: str | None) -> str | None:
    """One line, or nothing. Nobody has to say what they worked on."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise FocusValidationError("Invalid title")
    text = " ".join(unicodedata.normalize("NFC", value).split())
    if not text:
        return None
    if len(text) > TITLE_LIMIT or any(
        unicodedata.category(character) in ("Cc", "Cs") for character in text
    ):
        raise FocusValidationError("Invalid title")
    return text


@dataclass(frozen=True, slots=True)
class FocusIntent:
    title: str | None
    plan_item_id: UUID | None
    local_date: date
    started_at: datetime
    ended_at: datetime
    # Without the pauses.
    focused_seconds: int
    planned_minutes: int

    def normalized(self) -> "FocusIntent":
        try:
            started, ended = utc(self.started_at), utc(self.ended_at)
        except PlanValidationError:
            raise FocusValidationError("An offset is required") from None
        if (
            type(self.focused_seconds) is not int
            or type(self.planned_minutes) is not int
            or not MIN_SECONDS <= self.focused_seconds <= MAX_SECONDS
            or not 1 <= self.planned_minutes <= MAX_PLANNED_MINUTES
        ):
            raise FocusValidationError("Invalid length")
        lasted = (ended - started).total_seconds()
        if not self.focused_seconds - ROUNDING_SECONDS <= lasted <= 86_400:
            raise FocusValidationError("Invalid times")
        return replace(
            self, title=clean_title(self.title), started_at=started, ended_at=ended
        )


@dataclass(frozen=True, slots=True)
class FocusRound:
    id: UUID
    user_account_id: UUID
    intent: FocusIntent
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class FocusDay:
    local_date: date
    focused_seconds: int = 0
    round_count: int = 0


@dataclass(frozen=True, slots=True)
class FocusView:
    today: date
    # Oldest first. The last one is today.
    days: tuple[FocusDay, ...]
    # Today's rounds, the newest first.
    rounds: tuple[FocusRound, ...]
    # Own words from before, the newest first. Not the names of tasks.
    recent_titles: tuple[str, ...]


def history_start(today: date) -> date:
    return today - timedelta(days=HISTORY_DAYS - 1)


def last_days(today: date, days: Iterable[FocusDay]) -> tuple[FocusDay, ...]:
    by_date = {day.local_date: day for day in days}
    start = history_start(today)
    dates = (start + timedelta(days=offset) for offset in range(HISTORY_DAYS))
    return tuple(by_date.get(day, FocusDay(day)) for day in dates)
