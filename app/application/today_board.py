"""Everything the Today screen lists, in one read. Facts only: the app owns the words."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from app.application.planning import PlanService
from app.domain.plan_read import ordering_key
from app.domain.planning import PlanItem, timezone_info, utc
from app.domain.today import ActionIdentifier

DAYS = 7
MAX_ITEMS = 100
MAX_EARLIER = 20


@dataclass(frozen=True, slots=True)
class BoardDay:
    local_date: date
    item_count: int
    completed_count: int


@dataclass(frozen=True, slots=True)
class TodayBoard:
    generated_at: datetime
    timezone: str
    local_date: date
    items: tuple[PlanItem, ...]
    item_count: int
    completed_count: int
    days: tuple[BoardDay, ...]
    earlier: tuple[PlanItem, ...]
    earlier_count: int
    actions: tuple[ActionIdentifier, ...]


class TodayBoardService:
    def __init__(self, plans: PlanService) -> None:
        self.plans = plans

    def get(self, account_id: UUID, timezone: str, request_id: str) -> TodayBoard:
        zone = timezone_info(timezone)
        now = utc(self.plans.clock())
        today = now.astimezone(zone).date()
        first = today - timedelta(days=DAYS - 1)
        with self.plans.factory(request_id) as unit:
            items = sorted(
                unit.plans.selected_date_facts(account_id, today), key=ordering_key
            )
            counts = unit.plans.day_counts(account_id, first, today)
            earlier_count, earlier = unit.plans.open_before(
                account_id, today, MAX_EARLIER
            )
        completed = sum(item.completed_at is not None for item in items)
        # Today is counted from the list itself, so the two can never disagree.
        counts[today] = (len(items), completed)
        if self.plans.diagnostic:
            self.plans.diagnostic.emit(
                "today_board_read", request_id, account_id, None, 0
            )
        return TodayBoard(
            generated_at=now,
            timezone=timezone,
            local_date=today,
            items=tuple(items[:MAX_ITEMS]),
            item_count=len(items),
            completed_count=completed,
            days=tuple(
                BoardDay(day, *counts.get(day, (0, 0)))
                for day in (first + timedelta(days=offset) for offset in range(DAYS))
            ),
            earlier=tuple(earlier),
            earlier_count=earlier_count,
            actions=tuple(ActionIdentifier),
        )
