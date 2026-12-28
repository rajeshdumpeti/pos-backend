"""PostgreSQL Focus repository, Unit of Work and composition."""

import logging
from datetime import date
from typing import Never
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.application.focus import FocusService
from app.domain.focus import FocusDay, FocusIntent, FocusRound, FocusUnavailableError
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_session_factory
from app.infrastructure.database_diagnostics import (
    log_database_failure,
    raise_safe_database_error,
)
from app.infrastructure.focus_models import FocusRoundModel
from app.infrastructure.onboarding import SqlAlchemyOnboardingUnitOfWork
from app.infrastructure.planning_models import PlanItemModel

LOGGER = logging.getLogger("pos.focus.persistence")
_OPERATIONS = ("focus_round_save", "focus_round_delete")


def _round(row) -> FocusRound:
    return FocusRound(
        row.id,
        row.user_account_id,
        FocusIntent(
            row.title,
            row.plan_item_id,
            row.local_date,
            row.started_at,
            row.ended_at,
            row.focused_seconds,
            row.planned_minutes,
        ),
        row.created_at,
        row.updated_at,
    )


class SqlAlchemyFocusRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def lock_account(self, account_id: UUID) -> None:
        self._session.execute(
            select(UserAccountModel.id)
            .where(UserAccountModel.id == account_id)
            .with_for_update()
        )

    def round(self, account_id: UUID, round_id: UUID) -> FocusRound | None:
        row = self._session.execute(
            select(FocusRoundModel.__table__).where(
                FocusRoundModel.id == round_id,
                FocusRoundModel.user_account_id == account_id,
            )
        ).one_or_none()
        return None if row is None else _round(row)

    def is_id_taken(self, round_id: UUID) -> bool:
        return (
            self._session.scalar(
                select(FocusRoundModel.id).where(FocusRoundModel.id == round_id)
            )
            is not None
        )

    def owns_plan_item(self, account_id: UUID, item_id: UUID) -> bool:
        return (
            self._session.scalar(
                select(PlanItemModel.id).where(
                    PlanItemModel.id == item_id,
                    PlanItemModel.user_account_id == account_id,
                )
            )
            is not None
        )

    def count_on(self, account_id: UUID, day: date) -> int:
        return (
            self._session.scalar(
                select(func.count())
                .select_from(FocusRoundModel)
                .where(
                    FocusRoundModel.user_account_id == account_id,
                    FocusRoundModel.local_date == day,
                )
            )
            or 0
        )

    def save(self, value: FocusRound) -> None:
        intent = value.intent
        changing = {
            "title": intent.title,
            "plan_item_id": intent.plan_item_id,
            "local_date": intent.local_date,
            "started_at": intent.started_at,
            "ended_at": intent.ended_at,
            "focused_seconds": intent.focused_seconds,
            "planned_minutes": intent.planned_minutes,
            "updated_at": value.updated_at,
        }
        statement = insert(FocusRoundModel).values(
            id=value.id,
            user_account_id=value.user_account_id,
            created_at=value.created_at,
            **changing,
        )
        self._session.execute(
            statement.on_conflict_do_update(
                index_elements=["id"],
                set_=changing,
                # Never somebody else's row, whatever happened before this statement.
                where=FocusRoundModel.user_account_id == value.user_account_id,
            )
        )

    def delete(self, account_id: UUID, round_id: UUID) -> bool:
        result = self._session.execute(
            delete(FocusRoundModel)
            .where(
                FocusRoundModel.id == round_id,
                FocusRoundModel.user_account_id == account_id,
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1

    def days(self, account_id: UUID, start: date, end: date) -> list[FocusDay]:
        rows = self._session.execute(
            select(
                FocusRoundModel.local_date,
                func.sum(FocusRoundModel.focused_seconds).label("seconds"),
                func.count().label("rounds"),
            )
            .where(
                FocusRoundModel.user_account_id == account_id,
                FocusRoundModel.local_date.between(start, end),
            )
            .group_by(FocusRoundModel.local_date)
        )
        return [FocusDay(row.local_date, int(row.seconds), row.rounds) for row in rows]

    def rounds_on(self, account_id: UUID, day: date, limit: int) -> list[FocusRound]:
        return [
            _round(row)
            for row in self._session.execute(
                select(FocusRoundModel.__table__)
                .where(
                    FocusRoundModel.user_account_id == account_id,
                    FocusRoundModel.local_date == day,
                )
                .order_by(FocusRoundModel.ended_at.desc(), FocusRoundModel.id.desc())
                .limit(limit)
            )
        ]

    def recent_titles(self, account_id: UUID, limit: int) -> list[str]:
        newest = func.max(FocusRoundModel.ended_at)
        return list(
            self._session.scalars(
                select(FocusRoundModel.title)
                .where(
                    FocusRoundModel.user_account_id == account_id,
                    FocusRoundModel.title.is_not(None),
                    FocusRoundModel.plan_item_id.is_(None),
                )
                .group_by(FocusRoundModel.title)
                .order_by(newest.desc(), FocusRoundModel.title)
                .limit(limit)
            )
        )


class SqlAlchemyFocusUnitOfWork(SqlAlchemyOnboardingUnitOfWork):
    @property
    def focus(self) -> SqlAlchemyFocusRepository:
        return SqlAlchemyFocusRepository(self._require())

    def _raise(self, operation: str, error: SQLAlchemyError) -> Never:
        log_database_failure(
            LOGGER,
            operation="focus_transaction",
            category="unavailable",
            request_id=self._request_id,
        )
        raise_safe_database_error(
            FocusUnavailableError, "Focus persistence is unavailable", error
        )


class SafeFocusDiagnostic:
    """Codes only: never a title, a length or an identifier."""

    def emit(self, operation: str, request_id: str) -> None:
        if operation not in _OPERATIONS:
            return
        try:
            LOGGER.info(
                "focus_operation_succeeded",
                extra={
                    "operation": operation,
                    "outcome": "succeeded",
                    "request_id": request_id if len(request_id) <= 64 else "redacted",
                },
            )
        except Exception:
            pass


def compose_focus(engine) -> FocusService:
    factory = create_session_factory(engine)
    return FocusService(
        lambda request_id: SqlAlchemyFocusUnitOfWork(factory, request_id=request_id),
        diagnostic=SafeFocusDiagnostic(),
    )
