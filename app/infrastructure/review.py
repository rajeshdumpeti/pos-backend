"""PostgreSQL Review repository, Unit of Work and composition.

Review reads the tables of the other parts and never writes them.
"""

import logging
from collections import defaultdict
from datetime import date, datetime
from typing import Never
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.application.review import ReviewService
from app.domain.focus import FocusDay
from app.domain.planning import PlanItem, PlanMove
from app.domain.review import (
    MAX_BUSY,
    Busy,
    Change,
    ChangeKind,
    DayAnswer,
    FocusTop,
    Reason,
    Review,
    ReviewUnavailableError,
)
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_session_factory
from app.infrastructure.database_diagnostics import (
    log_database_failure,
    raise_safe_database_error,
)
from app.infrastructure.focus import SqlAlchemyFocusRepository
from app.infrastructure.focus_models import FocusRoundModel
from app.infrastructure.food_models import FoodEntryModel
from app.infrastructure.onboarding import SqlAlchemyOnboardingUnitOfWork
from app.infrastructure.planning import SqlAlchemyPlanRepository
from app.infrastructure.planning_models import PlanItemModel, PlanItemMoveModel
from app.infrastructure.review_models import (
    ReviewDayModel,
    ReviewLeftOutModel,
    ReviewWeekModel,
)
from app.infrastructure.water import SqlAlchemyWaterRepository
from app.infrastructure.water_models import WaterDayModel
from app.infrastructure.workout_models import WorkoutModel

LOGGER = logging.getLogger("pos.review.persistence")
_OPERATIONS = ("review_week_change", "review_day_change", "review_observation_change")


def _review(row) -> Review:
    return Review(
        row.proud_key,
        row.proud_title,
        row.reason_item_id,
        None if row.reason_code is None else Reason(row.reason_code),
        row.reason_text,
        row.note,
        row.observation_code,
        (
            None
            if row.change_kind is None
            else Change(
                ChangeKind(row.change_kind),
                row.change_title,
                row.change_item_id,
                row.change_item_moved_at,
            )
        ),
        row.reviewed_at,
    )


class SqlAlchemyReviewRepository:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._plans = SqlAlchemyPlanRepository(session)

    def lock_account(self, account_id: UUID) -> None:
        self._session.execute(
            select(UserAccountModel.id)
            .where(UserAccountModel.id == account_id)
            .with_for_update()
        )

    def _upsert(self, model, where: dict, values: dict, now: datetime) -> None:
        statement = insert(model).values(
            id=uuid4(), **where, **values, created_at=now, updated_at=now
        )
        self._session.execute(
            statement.on_conflict_do_update(
                index_elements=list(where),
                set_={**values, "updated_at": func.greatest(model.created_at, now)},
            )
        )

    def review(self, account_id: UUID, start: date) -> Review | None:
        row = self._session.execute(
            select(ReviewWeekModel.__table__).where(
                ReviewWeekModel.user_account_id == account_id,
                ReviewWeekModel.week_start == start,
            )
        ).one_or_none()
        return None if row is None else _review(row)

    def save_review(
        self, account_id: UUID, start: date, value: Review, now: datetime
    ) -> None:
        change = value.change
        self._upsert(
            ReviewWeekModel,
            {"user_account_id": account_id, "week_start": start},
            {
                "proud_key": value.proud_key,
                "proud_title": value.proud_title,
                "reason_item_id": value.reason_item_id,
                "reason_code": value.reason,
                "reason_text": value.reason_text,
                "note": value.note,
                "observation_code": value.observation,
                "change_kind": change.kind if change else None,
                "change_title": change.title if change else None,
                "change_item_id": change.plan_item_id if change else None,
                "change_item_moved_at": change.item_moved_at if change else None,
                "reviewed_at": value.reviewed_at,
            },
            now,
        )

    def days(self, account_id: UUID, first: date, last: date) -> list[DayAnswer]:
        rows = self._session.execute(
            select(
                ReviewDayModel.local_date,
                ReviewDayModel.good_title,
                ReviewDayModel.note,
            )
            .where(
                ReviewDayModel.user_account_id == account_id,
                ReviewDayModel.local_date.between(first, last),
                or_(
                    ReviewDayModel.good_title.is_not(None),
                    ReviewDayModel.note.is_not(None),
                ),
            )
            .order_by(ReviewDayModel.local_date)
        )
        return [DayAnswer(row.local_date, row.good_title, row.note) for row in rows]

    def save_day(self, account_id: UUID, value: DayAnswer, now: datetime) -> None:
        self._upsert(
            ReviewDayModel,
            {"user_account_id": account_id, "local_date": value.local_date},
            {"good_title": value.good_title, "note": value.note},
            now,
        )

    def left_out(self, account_id: UUID) -> list[str]:
        return list(
            self._session.scalars(
                select(ReviewLeftOutModel.observation_code).where(
                    ReviewLeftOutModel.user_account_id == account_id
                )
            )
        )

    def leave_out(self, account_id: UUID, code: str, now: datetime) -> None:
        self._session.execute(
            insert(ReviewLeftOutModel)
            .values(
                id=uuid4(),
                user_account_id=account_id,
                observation_code=code,
                created_at=now,
            )
            .on_conflict_do_nothing(
                index_elements=["user_account_id", "observation_code"]
            )
        )

    def bring_back(self, account_id: UUID, code: str) -> None:
        self._session.execute(
            delete(ReviewLeftOutModel)
            .where(
                ReviewLeftOutModel.user_account_id == account_id,
                ReviewLeftOutModel.observation_code == code,
            )
            .execution_options(synchronize_session=False)
        )

    # ---------- facts of the other parts, read only ----------

    def item(self, account_id: UUID, item_id: UUID) -> PlanItem | None:
        return self._plans.get(account_id, item_id)

    def moves(self, account_id: UUID, start: datetime, end: datetime) -> list[PlanMove]:
        model = PlanItemMoveModel
        rows = self._session.execute(
            select(model.__table__)
            .where(
                model.user_account_id == account_id,
                model.moved_at >= start,
                model.moved_at < end,
            )
            .order_by(model.moved_at, model.id)
        )
        return [
            PlanMove(
                row.plan_item_id,
                row.user_account_id,
                row.from_date,
                row.to_date,
                row.from_start_at,
                row.to_start_at,
                row.moved_at,
            )
            for row in rows
        ]

    def tasks(
        self,
        account_id: UUID,
        days: tuple[date, date],
        instants: tuple[datetime, datetime],
        also: frozenset[UUID],
    ) -> list[PlanItem]:
        # One statement, so a task can never be both finished and open in one answer.
        return self._plans._list(
            select(PlanItemModel)
            .where(
                PlanItemModel.user_account_id == account_id,
                or_(
                    PlanItemModel.scheduled_for_date.between(*days),
                    and_(
                        PlanItemModel.completed_at >= instants[0],
                        PlanItemModel.completed_at < instants[1],
                    ),
                    PlanItemModel.id.in_(also),
                ),
            )
            .order_by(PlanItemModel.scheduled_for_date, PlanItemModel.id)
        )

    def busy(
        self, account_id: UUID, first: date, last: date
    ) -> dict[date, tuple[Busy, ...]]:
        found: dict[date, list[Busy]] = defaultdict(list)
        rows = self._session.execute(
            select(
                PlanItemModel.scheduled_for_date,
                PlanItemModel.scheduled_start_at,
                PlanItemModel.scheduled_end_at,
            )
            .where(
                PlanItemModel.user_account_id == account_id,
                PlanItemModel.scheduled_for_date.between(first, last),
                PlanItemModel.scheduled_start_at.is_not(None),
                PlanItemModel.completed_at.is_(None),
            )
            .order_by(PlanItemModel.scheduled_start_at)
        )
        for day, start, end in rows:
            if len(found[day]) < MAX_BUSY:
                found[day].append(Busy(start, end))
        return {day: tuple(busy) for day, busy in found.items()}

    def water(
        self, account_id: UUID, first: date, last: date
    ) -> list[tuple[date, int]]:
        store = SqlAlchemyWaterRepository(self._session)
        return [
            (day.local_date, len(day.glasses))
            for day in store.days(account_id, first, last)
        ]

    def focus(self, account_id: UUID, first: date, last: date) -> list[FocusDay]:
        return SqlAlchemyFocusRepository(self._session).days(account_id, first, last)

    def focus_top(self, account_id: UUID, first: date, last: date) -> FocusTop | None:
        seconds = func.sum(FocusRoundModel.focused_seconds).label("seconds")
        row = self._session.execute(
            select(FocusRoundModel.title, seconds)
            .where(
                FocusRoundModel.user_account_id == account_id,
                FocusRoundModel.local_date.between(first, last),
                FocusRoundModel.title.is_not(None),
            )
            .group_by(FocusRoundModel.title)
            .order_by(seconds.desc(), FocusRoundModel.title)
            .limit(1)
        ).one_or_none()
        return None if row is None else FocusTop(row.title, int(row.seconds))

    def has_records_before(self, account_id: UUID, day: date) -> bool:
        dated = (
            (PlanItemModel, PlanItemModel.scheduled_for_date),
            (WaterDayModel, WaterDayModel.local_date),
            (FocusRoundModel, FocusRoundModel.local_date),
            (WorkoutModel, WorkoutModel.local_date),
            (FoodEntryModel, FoodEntryModel.local_date),
        )
        return bool(
            self._session.scalar(
                select(
                    or_(
                        *(
                            select(model.id)
                            .where(model.user_account_id == account_id, column < day)
                            .exists()
                            for model, column in dated
                        )
                    )
                )
            )
        )


class SqlAlchemyReviewUnitOfWork(SqlAlchemyOnboardingUnitOfWork):
    @property
    def reviews(self) -> SqlAlchemyReviewRepository:
        return SqlAlchemyReviewRepository(self._require())

    def _raise(self, operation: str, error: SQLAlchemyError) -> Never:
        log_database_failure(
            LOGGER,
            operation="review_transaction",
            category="unavailable",
            request_id=self._request_id,
        )
        raise_safe_database_error(
            ReviewUnavailableError, "Review persistence is unavailable", error
        )


class SafeReviewDiagnostic:
    """Codes only: never a word, a reason or an identifier."""

    def emit(self, operation: str, request_id: str) -> None:
        if operation not in _OPERATIONS:
            return
        try:
            LOGGER.info(
                "review_operation_succeeded",
                extra={
                    "operation": operation,
                    "outcome": "succeeded",
                    "request_id": request_id if len(request_id) <= 64 else "redacted",
                },
            )
        except Exception:
            pass


def compose_review(engine, *, with_water: bool, with_focus: bool) -> ReviewService:
    factory = create_session_factory(engine)
    return ReviewService(
        lambda request_id: SqlAlchemyReviewUnitOfWork(factory, request_id=request_id),
        with_water=with_water,
        with_focus=with_focus,
        diagnostic=SafeReviewDiagnostic(),
    )
