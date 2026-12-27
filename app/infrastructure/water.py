"""PostgreSQL Water repository, Unit of Work and composition."""

import logging
from datetime import date, datetime
from typing import Never
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.application.water import WaterService
from app.domain.water import GLASS_COUNT, WaterDay, WaterUnavailableError
from app.infrastructure.database import create_session_factory
from app.infrastructure.database_diagnostics import (
    log_database_failure,
    raise_safe_database_error,
)
from app.infrastructure.onboarding import SqlAlchemyOnboardingUnitOfWork
from app.infrastructure.water_models import WaterDayModel

LOGGER = logging.getLogger("pos.water.persistence")


def _mask(glasses: frozenset[int]) -> int:
    return sum(1 << (glass - 1) for glass in glasses)


def _glasses(mask: int) -> frozenset[int]:
    return frozenset(
        glass for glass in range(1, GLASS_COUNT + 1) if mask & (1 << (glass - 1))
    )


class SqlAlchemyWaterRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def days(self, account_id: UUID, start: date, end: date) -> list[WaterDay]:
        rows = self._session.execute(
            select(WaterDayModel.local_date, WaterDayModel.glass_mask).where(
                WaterDayModel.user_account_id == account_id,
                WaterDayModel.local_date.between(start, end),
            )
        )
        return [WaterDay(row.local_date, _glasses(row.glass_mask)) for row in rows]

    def has_days_before(self, account_id: UUID, day: date) -> bool:
        return bool(
            self._session.scalar(
                select(
                    select(WaterDayModel.id)
                    .where(
                        WaterDayModel.user_account_id == account_id,
                        WaterDayModel.local_date < day,
                    )
                    .exists()
                )
            )
        )

    def save(self, account_id: UUID, day: WaterDay, now: datetime) -> None:
        # One statement, so two phones saving at once can never make two rows.
        statement = insert(WaterDayModel).values(
            id=uuid4(),
            user_account_id=account_id,
            local_date=day.local_date,
            glass_mask=_mask(day.glasses),
            created_at=now,
            updated_at=now,
        )
        self._session.execute(
            statement.on_conflict_do_update(
                index_elements=["user_account_id", "local_date"],
                set_={
                    "glass_mask": statement.excluded.glass_mask,
                    "updated_at": func.greatest(
                        WaterDayModel.created_at, statement.excluded.updated_at
                    ),
                },
            )
        )

    def clear(self, account_id: UUID, day: date) -> None:
        self._session.execute(
            delete(WaterDayModel)
            .where(
                WaterDayModel.user_account_id == account_id,
                WaterDayModel.local_date == day,
            )
            .execution_options(synchronize_session=False)
        )


class SqlAlchemyWaterUnitOfWork(SqlAlchemyOnboardingUnitOfWork):
    @property
    def water(self) -> SqlAlchemyWaterRepository:
        return SqlAlchemyWaterRepository(self._require())

    def _raise(self, operation: str, error: SQLAlchemyError) -> Never:
        log_database_failure(
            LOGGER,
            operation="water_transaction",
            category="unavailable",
            request_id=self._request_id,
        )
        raise_safe_database_error(
            WaterUnavailableError, "Water persistence is unavailable", error
        )


class SafeWaterDiagnostic:
    """Codes only: never a date, a count or an identifier."""

    def emit(self, operation: str, request_id: str) -> None:
        if operation != "water_day_set":
            return
        try:
            LOGGER.info(
                "water_operation_succeeded",
                extra={
                    "operation": operation,
                    "outcome": "succeeded",
                    "request_id": request_id if len(request_id) <= 64 else "redacted",
                },
            )
        except Exception:
            pass


def compose_water(engine) -> WaterService:
    factory = create_session_factory(engine)
    return WaterService(
        lambda request_id: SqlAlchemyWaterUnitOfWork(factory, request_id=request_id),
        diagnostic=SafeWaterDiagnostic(),
    )
