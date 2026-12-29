"""Review use cases. Every operation is scoped to the authenticated account."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from app.domain.focus import FocusDay
from app.domain.planning import (
    PlanItem,
    PlanMove,
    PlanValidationError,
    timezone_info,
    utc,
)
from app.domain.review import (
    DAY_NOTE_LIMIT,
    KEY_LIMIT,
    MAX_DAY_BACKDATE,
    MAX_TASKS,
    NOTE_LIMIT,
    REASON_LIMIT,
    TITLE_LIMIT,
    WEEK_DAYS,
    Busy,
    Change,
    ChangeKind,
    ComingDay,
    DayAnswer,
    FocusTop,
    Review,
    ReviewTask,
    ReviewValidationError,
    ReviewWeek,
    WeekBefore,
    bounds,
    check_week,
    clean,
    clean_code,
    coming_days,
    paths,
    week_end,
)

WEEK_FIELDS = frozenset(
    {
        "proud_key",
        "proud_title",
        "reason_item_id",
        "reason",
        "reason_text",
        "note",
        "observation",
        "change",
        "is_reviewed",
    }
)
DAY_FIELDS = frozenset({"good_title", "note"})


class ReviewRepository(Protocol):
    def lock_account(self, account_id: UUID) -> None: ...
    def review(self, account_id: UUID, start: date) -> Review | None: ...
    def save_review(
        self, account_id: UUID, start: date, value: Review, now: datetime
    ) -> None: ...
    def days(self, account_id: UUID, first: date, last: date) -> list[DayAnswer]: ...
    def save_day(self, account_id: UUID, value: DayAnswer, now: datetime) -> None: ...
    def left_out(self, account_id: UUID) -> list[str]: ...
    def leave_out(self, account_id: UUID, code: str, now: datetime) -> None: ...
    def bring_back(self, account_id: UUID, code: str) -> None: ...
    def item(self, account_id: UUID, item_id: UUID) -> PlanItem | None: ...
    def moves(
        self, account_id: UUID, start: datetime, end: datetime
    ) -> list[PlanMove]: ...
    def tasks(
        self,
        account_id: UUID,
        days: tuple[date, date],
        instants: tuple[datetime, datetime],
        also: frozenset[UUID],
    ) -> list[PlanItem]: ...
    def busy(
        self, account_id: UUID, first: date, last: date
    ) -> dict[date, tuple[Busy, ...]]: ...
    def water(
        self, account_id: UUID, first: date, last: date
    ) -> list[tuple[date, int]]: ...
    def focus(self, account_id: UUID, first: date, last: date) -> list[FocusDay]: ...
    def focus_top(
        self, account_id: UUID, first: date, last: date
    ) -> FocusTop | None: ...
    def has_records_before(self, account_id: UUID, day: date) -> bool: ...


class ReviewUnitOfWork(Protocol):
    @property
    def reviews(self) -> ReviewRepository: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...
    def commit(self) -> None: ...


class ReviewDiagnostic(Protocol):
    def emit(self, operation: str, request_id: str) -> None: ...


class ReviewService:
    def __init__(
        self,
        unit_of_work: Callable[[str], ReviewUnitOfWork],
        *,
        with_water: bool,
        with_focus: bool,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        diagnostic: ReviewDiagnostic | None = None,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._with_water = with_water
        self._with_focus = with_focus
        self._clock = clock
        self._diagnostic = diagnostic

    def week(
        self, account_id: UUID, start: date, timezone: str, request_id: str
    ) -> ReviewWeek:
        zone, today = self._now_in(timezone)
        check_week(start, today)
        with self._unit_of_work(request_id) as work:
            return self._week(work.reviews, account_id, start, today, zone)

    def change_week(
        self,
        account_id: UUID,
        start: date,
        changes: dict[str, object],
        timezone: str,
        request_id: str,
    ) -> ReviewWeek:
        """Only the given answers change, so two screens never undo each other."""
        if not changes or not set(changes) <= WEEK_FIELDS:
            raise ReviewValidationError("Invalid change")
        zone, today = self._now_in(timezone)
        check_week(start, today)
        with self._unit_of_work(request_id) as work:
            store = work.reviews
            store.lock_account(account_id)
            now = utc(self._clock())
            current = store.review(account_id, start) or Review()
            changed = self._changed(store, account_id, current, dict(changes), now)
            if changed != current:
                store.save_review(account_id, start, changed, now)
            view = self._week(store, account_id, start, today, zone)
            work.commit()
        self._emit("review_week_change", request_id)
        return view

    def _changed(
        self,
        store: ReviewRepository,
        account_id: UUID,
        current: Review,
        changes: dict,
        now: datetime,
    ) -> Review:
        reviewed = changes.pop("is_reviewed", None)
        limits = {
            "proud_key": KEY_LIMIT,
            "proud_title": TITLE_LIMIT,
            "reason_text": REASON_LIMIT,
        }
        for name, limit in limits.items():
            if name in changes:
                changes[name] = clean(changes[name], limit)
        if "note" in changes:
            changes["note"] = clean(changes["note"], NOTE_LIMIT, lines=True)
        if changes.get("observation") is not None:
            clean_code(changes["observation"])
        if changes.get("reason_item_id") is not None:
            if store.item(account_id, changes["reason_item_id"]) is None:
                changes["reason_item_id"] = None
        if changes.get("change") is not None:
            changes["change"] = self._clean_change(store, account_id, changes["change"])
        value = replace(current, **changes)
        if (value.proud_key is None) != (value.proud_title is None):
            raise ReviewValidationError("A star needs its thing")
        if reviewed is not None:
            value = replace(
                value, reviewed_at=(value.reviewed_at or now) if reviewed else None
            )
        return value

    @staticmethod
    def _clean_change(
        store: ReviewRepository, account_id: UUID, change: Change
    ) -> Change:
        title = clean(change.title, TITLE_LIMIT)
        if change.kind is ChangeKind.NONE:
            return Change(ChangeKind.NONE)
        if title is None:
            raise ReviewValidationError("A change needs its words")
        if change.kind is ChangeKind.LET_GO or change.plan_item_id is None:
            return Change(change.kind, title)
        item = store.item(account_id, change.plan_item_id)
        if item is None:
            return Change(change.kind, title)
        return Change(change.kind, title, item.id, item.updated_at)

    def change_day(
        self,
        account_id: UUID,
        day: date,
        changes: dict[str, object],
        timezone: str,
        request_id: str,
    ) -> ReviewWeek:
        if not changes or not set(changes) <= DAY_FIELDS:
            raise ReviewValidationError("Invalid change")
        zone, today = self._now_in(timezone)
        if not today - timedelta(days=MAX_DAY_BACKDATE) <= day <= today:
            raise ReviewValidationError("Invalid date")
        values = {
            name: clean(
                value,
                DAY_NOTE_LIMIT if name == "note" else TITLE_LIMIT,
                lines=name == "note",
            )
            for name, value in changes.items()
        }
        start = day - timedelta(days=day.weekday())
        with self._unit_of_work(request_id) as work:
            store = work.reviews
            store.lock_account(account_id)
            current = next(iter(store.days(account_id, day, day)), DayAnswer(day))
            changed = replace(current, **values)
            if changed != current:
                store.save_day(account_id, changed, utc(self._clock()))
            view = self._week(store, account_id, start, today, zone)
            work.commit()
        self._emit("review_day_change", request_id)
        return view

    def leave_out(
        self,
        account_id: UUID,
        code: str,
        is_left_out: bool,
        start: date,
        timezone: str,
        request_id: str,
    ) -> ReviewWeek:
        """When something is not right, the coach never says it again until it is brought back."""
        clean_code(code)
        zone, today = self._now_in(timezone)
        check_week(start, today)
        with self._unit_of_work(request_id) as work:
            store = work.reviews
            if is_left_out:
                store.leave_out(account_id, code, utc(self._clock()))
            else:
                store.bring_back(account_id, code)
            view = self._week(store, account_id, start, today, zone)
            work.commit()
        self._emit("review_observation_change", request_id)
        return view

    def _week(
        self,
        store: ReviewRepository,
        account_id: UUID,
        start: date,
        today: date,
        zone: ZoneInfo,
    ) -> ReviewWeek:
        end = week_end(start)
        instants = bounds(start, end, zone)
        review = store.review(account_id, start)
        last = store.review(account_id, start - timedelta(days=WEEK_DAYS))
        found = paths(
            store.moves(account_id, *instants),
            [one.change for one in (review, last) if one is not None],
        )
        tasks = store.tasks(account_id, (start, end), instants, frozenset(found))
        coming = coming_days(start, today)
        busy = store.busy(account_id, coming[0], coming[-1])
        last_item = last.change.plan_item_id if last and last.change else None
        return ReviewWeek(
            today=today,
            week_start=start,
            has_earlier=store.has_records_before(account_id, start),
            task_count=len(tasks),
            tasks=tuple(
                ReviewTask(item, found.get(item.id, ())) for item in tasks[:MAX_TASKS]
            ),
            water=(
                tuple(sorted(store.water(account_id, start, end)))
                if self._with_water
                else None
            ),
            focus=(
                tuple(
                    sorted(
                        store.focus(account_id, start, end),
                        key=lambda day: day.local_date,
                    )
                )
                if self._with_focus
                else None
            ),
            focus_top=(
                store.focus_top(account_id, start, end) if self._with_focus else None
            ),
            coming=tuple(ComingDay(day, busy.get(day, ())) for day in coming),
            days=tuple(store.days(account_id, start, end)),
            review=review,
            before=WeekBefore(
                last, None if last_item is None else store.item(account_id, last_item)
            ),
            left_out=tuple(sorted(store.left_out(account_id))),
        )

    def _now_in(self, timezone: str) -> tuple[ZoneInfo, date]:
        try:
            zone = timezone_info(timezone)
            return zone, utc(self._clock()).astimezone(zone).date()
        except PlanValidationError:
            raise ReviewValidationError("Invalid timezone") from None

    def _emit(self, operation: str, request_id: str) -> None:
        if self._diagnostic is not None:
            self._diagnostic.emit(operation, request_id)
