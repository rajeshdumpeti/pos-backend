"""Review: what a week looked like, and what the person decided about it.

The server gives facts and keeps answers. It never grades, never guesses and never fills a gap: a
day without a record is missing from the answer, not zero. The app owns the words and the pictures.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
import re
import unicodedata
from uuid import UUID
from zoneinfo import ZoneInfo

from app.domain.focus import FocusDay
from app.domain.planning import PlanItem, PlanMove

WEEK_DAYS = 7
MAX_TASKS = 500
MAX_BUSY = 100
TITLE_LIMIT = 200
KEY_LIMIT = 80
REASON_LIMIT = 160
NOTE_LIMIT = 400
DAY_NOTE_LIMIT = 300
# An evening can be answered a little later, never for a day that has not come.
MAX_DAY_BACKDATE = 31
CODE = re.compile(r"[a-z][a-z_]{0,31}")


class ReviewError(RuntimeError):
    pass


class ReviewValidationError(ReviewError):
    pass


class ReviewUnavailableError(ReviewError):
    pass


class ReviewDisabledError(ReviewError):
    """The off switch: Review is not turned on for this server."""


class Reason(StrEnum):
    NO_TIME = "no_time"
    HOW_TO_START = "how_to_start"
    NO_ENERGY = "no_energy"
    CAME_UP = "came_up"
    NOT_IMPORTANT = "not_important"


class ChangeKind(StrEnum):
    PLAN = "plan"
    LET_GO = "let_go"
    NONE = "none"


def clean(value: str | None, limit: int, *, lines: bool = False) -> str | None:
    """The person's words, or nothing. Line breaks stay only where a note may have them."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ReviewValidationError("Invalid text")
    text = unicodedata.normalize("NFC", value).replace("\r\n", "\n")
    text = text.strip() if lines else " ".join(text.split())
    if not text:
        return None
    if len(text) > limit or any(
        unicodedata.category(one) in ("Cc", "Cs") and not (lines and one in "\n\t")
        for one in text
    ):
        raise ReviewValidationError("Invalid text")
    return text


def clean_code(value: str) -> str:
    if not isinstance(value, str) or not CODE.fullmatch(value):
        raise ReviewValidationError("Invalid code")
    return value


@dataclass(frozen=True, slots=True)
class Change:
    """The one thing for next week. The title stays when the task is gone."""

    kind: ChangeKind
    title: str | None = None
    plan_item_id: UUID | None = None
    # When the task got its new place because of this review. That is not "moved again".
    item_moved_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Review:
    """The answers for one week. Everything is optional: nobody has to answer."""

    proud_key: str | None = None
    proud_title: str | None = None
    reason_item_id: UUID | None = None
    reason: Reason | None = None
    reason_text: str | None = None
    note: str | None = None
    observation: str | None = None
    change: Change | None = None
    reviewed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DayAnswer:
    local_date: date
    good_title: str | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewTask:
    item: PlanItem
    # The days it was planned for during this week, in order. Empty when it was never put off.
    path: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class FocusTop:
    title: str
    focused_seconds: int


@dataclass(frozen=True, slots=True)
class Busy:
    start_at: datetime
    end_at: datetime | None


@dataclass(frozen=True, slots=True)
class ComingDay:
    local_date: date
    busy: tuple[Busy, ...]


@dataclass(frozen=True, slots=True)
class WeekBefore:
    """What the coach needs to know about the week before this one."""

    review: Review | None
    # How the task of last week's change stands now. Nothing when it was deleted.
    change_item: PlanItem | None


@dataclass(frozen=True, slots=True)
class ReviewWeek:
    today: date
    week_start: date
    has_earlier: bool
    task_count: int
    tasks: tuple[ReviewTask, ...]
    # Only days with a record. None: this part is switched off on this server.
    water: tuple[tuple[date, int], ...] | None
    focus: tuple[FocusDay, ...] | None
    focus_top: FocusTop | None
    coming: tuple[ComingDay, ...]
    days: tuple[DayAnswer, ...]
    review: Review | None
    before: WeekBefore
    left_out: tuple[str, ...]

    @property
    def week_end(self) -> date:
        return week_end(self.week_start)


def week_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_end(start: date) -> date:
    return start + timedelta(days=WEEK_DAYS - 1)


def check_week(start: date, today: date) -> None:
    if start.weekday() != 0 or start > week_of(today) or start.year < 2000:
        raise ReviewValidationError("A week starts on a Monday and has begun")


def bounds(first: date, last: date, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """The instants of these local days, also when the clocks change in between."""

    def midnight(day: date) -> datetime:
        return datetime.combine(day, time(), zone).astimezone(UTC)

    return midnight(first), midnight(last + timedelta(days=1))


def coming_days(start: date, today: date) -> tuple[date, ...]:
    """The seven days a change can go to: after this week and never before tomorrow."""
    first = max(week_end(start), today) + timedelta(days=1)
    return tuple(first + timedelta(days=offset) for offset in range(WEEK_DAYS))


def path_of(moves: Sequence[PlanMove]) -> tuple[date, ...]:
    """The days one task was planned for, in order, when it was put off.

    Another time on the same day is not putting off. Taking a move back takes it off the path.
    Doing something earlier is not putting off either.
    """
    path: list[date] = []
    for move in moves:
        if move.from_date == move.to_date:
            continue
        if not path:
            path = [move.from_date]
        if move.to_date > path[-1]:
            path.append(move.to_date)
        elif len(path) > 1 and move.to_date == path[-2]:
            path.pop()
        else:
            path[-1] = move.to_date
    return tuple(path) if len(path) > 1 else ()


def paths(
    moves: Iterable[PlanMove], decided: Iterable[Change | None]
) -> Mapping[UUID, tuple[date, ...]]:
    """Paths by task. A move that came from a review was a decision, not another delay."""
    skip = {
        (change.plan_item_id, change.item_moved_at)
        for change in decided
        if change is not None and change.item_moved_at is not None
    }
    by_item: dict[UUID, list[PlanMove]] = {}
    for move in moves:
        if (move.plan_item_id, move.moved_at) not in skip:
            by_item.setdefault(move.plan_item_id, []).append(move)
    found = {item: path_of(own) for item, own in by_item.items()}
    return {item: path for item, path in found.items() if path}
