"""PostgreSQL Food repository, Unit of Work and composition."""

from collections.abc import Iterable
from dataclasses import asdict
from datetime import date, datetime, timedelta
import logging
from typing import Never
from uuid import UUID

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.application.food import FoodService
from app.domain.food import (
    Avoided,
    MAX_PRODUCTS,
    FoodEntry,
    FoodProduct,
    FoodSettings,
    FoodSource,
    FoodUnavailableError,
    Meal,
    NumbersFrom,
    Nutrients,
    OwnFood,
    Portion,
    SavedMeal,
)
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_session_factory
from app.infrastructure.database_diagnostics import (
    log_database_failure,
    raise_safe_database_error,
)
from app.infrastructure.food_models import (
    NUTRIENTS,
    FoodEntryModel,
    FoodProductModel,
    FoodSettingsModel,
    OwnFoodModel,
    SavedMealModel,
)
from app.infrastructure.onboarding import SqlAlchemyOnboardingUnitOfWork

LOGGER = logging.getLogger("pos.food.persistence")
_NO_SYNC = {"synchronize_session": False}
_KEPT = {"id", "user_account_id", "created_at"}


def _nutrients(row) -> Nutrients:
    return Nutrients(*(getattr(row, name) for name in NUTRIENTS))


def _entry(row: FoodEntryModel) -> FoodEntry:
    return FoodEntry(
        row.id,
        row.local_date,
        Meal(row.meal_code),
        row.eaten_minute,
        Portion(
            row.food_reference,
            row.name,
            row.picture_code,
            row.unit_name,
            row.unit_name_many,
            row.unit_milligrams,
            _nutrients(row),
            NumbersFrom(row.numbers_from),
            row.quantity_milli,
            row.is_in_grams,
        ),
        FoodSource(row.source_code),
        row.note,
    )


def _entry_values(entry: FoodEntry) -> dict:
    portion = entry.portion
    return {
        "id": entry.id,
        "local_date": entry.local_date,
        "meal_code": entry.meal.value,
        "eaten_minute": entry.eaten_minute,
        "food_reference": portion.food_reference,
        "name": portion.name,
        "picture_code": portion.picture,
        "unit_name": portion.unit_name,
        "unit_name_many": portion.unit_name_many,
        "unit_milligrams": portion.unit_milligrams,
        "quantity_milli": portion.quantity_milli,
        "is_in_grams": portion.is_in_grams,
        **asdict(portion.nutrients),
        "numbers_from": portion.numbers_from.value,
        "source_code": entry.source.value,
        "note": entry.note,
    }


def _item(value: dict) -> Portion:
    return Portion(
        **{
            **value,
            "nutrients": Nutrients(**value["nutrients"]),
            "numbers_from": NumbersFrom(value["numbers_from"]),
        }
    )


class SqlAlchemyFoodRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def lock_account(self, account_id: UUID) -> None:
        self._session.execute(
            select(UserAccountModel.id)
            .where(UserAccountModel.id == account_id)
            .with_for_update()
        )

    def _upsert(self, model, account_id: UUID, rows: list[dict], now: datetime) -> int:
        """Writes the rows, and never one that belongs to somebody else."""
        statement = insert(model).values(
            [{"user_account_id": account_id, "updated_at": now, **row} for row in rows]
        )
        written = self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[model.id],
                set_={
                    **{
                        name: statement.excluded[name]
                        for name in rows[0]
                        if name not in _KEPT
                    },
                    "updated_at": func.greatest(
                        model.created_at, statement.excluded.updated_at
                    ),
                },
                where=model.user_account_id == account_id,
            ).returning(model.id)
        )
        return len(written.all())

    def _delete(self, model, account_id: UUID, *where) -> None:
        self._session.execute(
            delete(model).where(model.user_account_id == account_id, *where),
            execution_options=_NO_SYNC,
        )

    # ------------------------------------------------------------------ settings

    def settings(self, account_id: UUID) -> FoodSettings | None:
        row = self._session.scalar(
            select(FoodSettingsModel).where(
                FoodSettingsModel.user_account_id == account_id
            )
        )
        return row and FoodSettings(
            row.calorie_goal,
            row.protein_goal_grams,
            row.fiber_goal_grams,
            row.are_calories_hidden,
            tuple(Avoided(one) for one in row.avoided),
            tuple(row.favorites),
        )

    def save_settings(
        self, account_id: UUID, settings: FoodSettings, now: datetime
    ) -> None:
        values = {
            "calorie_goal": settings.calorie_goal,
            "protein_goal_grams": settings.protein_goal_grams,
            "fiber_goal_grams": settings.fiber_goal_grams,
            "are_calories_hidden": settings.are_calories_hidden,
            "avoided": [one.value for one in settings.avoided],
            "favorites": list(settings.favorites),
        }
        statement = insert(FoodSettingsModel).values(
            user_account_id=account_id, created_at=now, updated_at=now, **values
        )
        self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[FoodSettingsModel.user_account_id],
                set_={
                    **{name: statement.excluded[name] for name in values},
                    "updated_at": func.greatest(
                        FoodSettingsModel.created_at, statement.excluded.updated_at
                    ),
                },
            )
        )

    # ------------------------------------------------------------------ entries

    def entries(self, account_id: UUID, start: date, end: date) -> list[FoodEntry]:
        rows = self._session.scalars(
            select(FoodEntryModel)
            .where(
                FoodEntryModel.user_account_id == account_id,
                FoodEntryModel.local_date.between(start, end),
            )
            .order_by(
                FoodEntryModel.local_date,
                FoodEntryModel.eaten_minute,
                FoodEntryModel.created_at,
                FoodEntryModel.id,
            )
        )
        return [_entry(row) for row in rows]

    def entries_by_id(self, account_id: UUID, ids: Iterable[UUID]) -> list[FoodEntry]:
        rows = self._session.scalars(
            select(FoodEntryModel).where(
                FoodEntryModel.user_account_id == account_id,
                FoodEntryModel.id.in_(list(ids)),
            )
        )
        return [_entry(row) for row in rows]

    def taken_entry_ids(self, account_id: UUID, ids: Iterable[UUID]) -> frozenset[UUID]:
        return frozenset(
            self._session.scalars(
                select(FoodEntryModel.id).where(
                    FoodEntryModel.user_account_id != account_id,
                    FoodEntryModel.id.in_(list(ids)),
                )
            )
        )

    def counts(self, account_id: UUID, days: Iterable[date]) -> dict[date, int]:
        rows = self._session.execute(
            select(FoodEntryModel.local_date, func.count())
            .where(
                FoodEntryModel.user_account_id == account_id,
                FoodEntryModel.local_date.in_(list(days)),
            )
            .group_by(FoodEntryModel.local_date)
        )
        return {day: count for day, count in rows}

    def save_entries(
        self, account_id: UUID, entries: Iterable[FoodEntry], now: datetime
    ) -> None:
        # A meal keeps the order in which it was said or picked.
        self._upsert(
            FoodEntryModel,
            account_id,
            [
                {
                    **_entry_values(entry),
                    "created_at": now + timedelta(microseconds=index),
                    "updated_at": now + timedelta(microseconds=index),
                }
                for index, entry in enumerate(entries)
            ],
            now,
        )

    def delete_entry(self, account_id: UUID, entry_id: UUID) -> None:
        self._delete(FoodEntryModel, account_id, FoodEntryModel.id == entry_id)

    def delete_all(self, account_id: UUID) -> None:
        for model in (FoodEntryModel, OwnFoodModel, SavedMealModel, FoodSettingsModel):
            self._delete(model, account_id)

    # ------------------------------------------------------------------ own foods, meals

    def own_foods(self, account_id: UUID) -> list[OwnFood]:
        rows = self._session.scalars(
            select(OwnFoodModel)
            .where(OwnFoodModel.user_account_id == account_id)
            .order_by(OwnFoodModel.created_at.desc(), OwnFoodModel.id)
        )
        return [
            OwnFood(
                row.id, row.name, row.unit_name, row.unit_milligrams, _nutrients(row)
            )
            for row in rows
        ]

    def save_own_food(self, account_id: UUID, food: OwnFood, now: datetime) -> bool:
        row = {
            "id": food.id,
            "name": food.name,
            "unit_name": food.unit_name,
            "unit_milligrams": food.unit_milligrams,
            **asdict(food.nutrients),
            "created_at": now,
        }
        return self._upsert(OwnFoodModel, account_id, [row], now) == 1

    def delete_own_food(self, account_id: UUID, food_id: UUID) -> None:
        self._delete(OwnFoodModel, account_id, OwnFoodModel.id == food_id)

    def saved_meals(self, account_id: UUID) -> list[SavedMeal]:
        rows = self._session.scalars(
            select(SavedMealModel)
            .where(SavedMealModel.user_account_id == account_id)
            .order_by(SavedMealModel.created_at.desc(), SavedMealModel.id)
        )
        return [
            SavedMeal(row.id, row.name, tuple(_item(one) for one in row.items))
            for row in rows
        ]

    def save_meal(self, account_id: UUID, meal: SavedMeal, now: datetime) -> bool:
        row = {
            "id": meal.id,
            "name": meal.name,
            "items": [asdict(item) for item in meal.items],
            "created_at": now,
        }
        return self._upsert(SavedMealModel, account_id, [row], now) == 1

    def delete_meal(self, account_id: UUID, meal_id: UUID) -> None:
        self._delete(SavedMealModel, account_id, SavedMealModel.id == meal_id)

    # ------------------------------------------------------------------ packaged foods

    def products(self, words: tuple[str, ...]) -> list[FoodProduct]:
        # Only letters and digits reach this point, so nobody can write search syntax.
        query = func.to_tsquery("simple", " & ".join(f"{word}:*" for word in words))
        model = FoodProductModel
        # "kind bar" is a Kind bar first, and Kinder after that. The last word may still be
        # half typed, so it only has to begin like this.
        whole = func.to_tsquery(
            "simple",
            " & ".join(
                [f"({word} | {word}s)" for word in words[:-1]] + [f"{words[-1]}:*"]
            ),
        )
        starts = case((model.search_text.startswith(words[0]), 0), else_=1)
        exact = case((model.search_vector.op("@@")(whole), 0), else_=1)
        rows = self._session.scalars(
            select(model)
            .where(model.search_vector.op("@@")(query))
            .order_by(exact, starts, func.length(model.name), model.name, model.gtin)
            .limit(MAX_PRODUCTS)
        )
        return [
            FoodProduct(
                row.gtin,
                row.name,
                row.picture_code,
                row.unit_name,
                row.unit_name_many,
                row.unit_milligrams,
                _nutrients(row),
                row.label_year,
            )
            for row in rows
        ]


class SqlAlchemyFoodUnitOfWork(SqlAlchemyOnboardingUnitOfWork):
    @property
    def food(self) -> SqlAlchemyFoodRepository:
        return SqlAlchemyFoodRepository(self._require())

    def _raise(self, operation: str, error: SQLAlchemyError) -> Never:
        log_database_failure(
            LOGGER,
            operation="food_transaction",
            category="unavailable",
            request_id=self._request_id,
        )
        raise_safe_database_error(
            FoodUnavailableError, "Food persistence is unavailable", error
        )


class SafeFoodDiagnostic:
    """Codes only: never a food, number, goal, note, date or identifier."""

    OPERATIONS = frozenset(
        {
            "food_settings_save",
            "food_entries_save",
            "food_entry_delete",
            "food_delete_all",
            "food_own_save",
            "food_own_delete",
            "food_meal_save",
            "food_meal_delete",
        }
    )

    def emit(self, operation: str, request_id: str) -> None:
        if operation not in self.OPERATIONS:
            return
        try:
            LOGGER.info(
                "food_operation_succeeded",
                extra={
                    "operation": operation,
                    "outcome": "succeeded",
                    "request_id": request_id if len(request_id) <= 64 else "redacted",
                },
            )
        except Exception:
            pass


def compose_food(engine) -> FoodService:
    factory = create_session_factory(engine)
    return FoodService(
        lambda request_id: SqlAlchemyFoodUnitOfWork(factory, request_id=request_id),
        diagnostic=SafeFoodDiagnostic(),
    )
