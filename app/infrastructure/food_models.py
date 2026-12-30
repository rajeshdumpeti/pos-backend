"""Food persistence. Owned by an account and removed with it."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, TSVECTOR, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.relational import RelationalBase

NUTRIENTS = (
    "energy_calories",
    "protein_milligrams",
    "carbs_milligrams",
    "fat_milligrams",
    "fiber_milligrams",
)


def _key() -> Mapped[UUID]:
    return mapped_column(PG_UUID(as_uuid=True), primary_key=True)


def _account(**options) -> Mapped[UUID]:
    return mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_accounts.id", ondelete="CASCADE"),
        nullable=False,
        **options,
    )


def _instant() -> Mapped[datetime]:
    return mapped_column(TIMESTAMP(timezone=True), nullable=False)


def _shared_checks() -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint("updated_at >= created_at", info={"purpose": "audit_order"}),
        CheckConstraint("length(btrim(name)) > 0", info={"purpose": "name_filled"}),
    )


def _nutrient_checks() -> tuple[CheckConstraint, ...]:
    # An unknown number is NULL. It passes, because NULL >= 0 is not false.
    return (
        CheckConstraint(
            " AND ".join(f"{name} >= 0" for name in NUTRIENTS),
            info={"purpose": "nutrients_not_negative"},
        ),
    )


class FoodSettingsModel(RelationalBase):
    __tablename__ = "food_settings"
    __table_args__ = (
        CheckConstraint(
            "calorie_goal BETWEEN 1200 AND 6000", info={"purpose": "calorie_goal"}
        ),
        CheckConstraint(
            "protein_goal_grams BETWEEN 20 AND 300", info={"purpose": "protein_goal"}
        ),
        CheckConstraint(
            "fiber_goal_grams BETWEEN 5 AND 80", info={"purpose": "fiber_goal"}
        ),
        CheckConstraint(
            "jsonb_typeof(avoided) = 'array' AND jsonb_typeof(favorites) = 'array'",
            info={"purpose": "lists_are_arrays"},
        ),
        CheckConstraint("updated_at >= created_at", info={"purpose": "audit_order"}),
    )
    user_account_id: Mapped[UUID] = _account(primary_key=True)
    calorie_goal: Mapped[int] = mapped_column(Integer, nullable=False)
    protein_goal_grams: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    fiber_goal_grams: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    are_calories_hidden: Mapped[bool] = mapped_column(Boolean, nullable=False)
    avoided: Mapped[list] = mapped_column(JSONB, nullable=False)
    favorites: Mapped[list] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _instant()
    updated_at: Mapped[datetime] = _instant()


class FoodEntryModel(RelationalBase):
    __tablename__ = "food_entries"
    __table_args__ = (
        CheckConstraint(
            "meal_code IN ('breakfast','lunch','dinner','snack')",
            info={"purpose": "supported_meal"},
        ),
        CheckConstraint(
            "eaten_minute BETWEEN 0 AND 1439", info={"purpose": "minute_of_day"}
        ),
        CheckConstraint(
            "source_code IN ('search','voice','again')",
            info={"purpose": "supported_source"},
        ),
        CheckConstraint(
            "numbers_from IN ('list','estimate','label','own')",
            info={"purpose": "supported_numbers"},
        ),
        CheckConstraint(
            "quantity_milli BETWEEN 1 AND 1000000",
            info={"purpose": "quantity_bounded"},
        ),
        CheckConstraint(
            "unit_milligrams > 0", info={"purpose": "unit_weight_positive"}
        ),
        CheckConstraint(
            "NOT is_in_grams OR unit_milligrams IS NOT NULL",
            info={"purpose": "grams_need_weight"},
        ),
        *_nutrient_checks(),
        *_shared_checks(),
        Index(None, "user_account_id", "local_date"),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    meal_code: Mapped[str] = mapped_column(String(16), nullable=False)
    eaten_minute: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    food_reference: Mapped[str | None] = mapped_column(String(80), nullable=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    picture_code: Mapped[str] = mapped_column(String(16), nullable=False)
    unit_name: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_name_many: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quantity_milli: Mapped[int] = mapped_column(Integer, nullable=False)
    is_in_grams: Mapped[bool] = mapped_column(Boolean, nullable=False)
    energy_calories: Mapped[int | None] = mapped_column(Integer, nullable=True)
    protein_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    carbs_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fat_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fiber_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    numbers_from: Mapped[str] = mapped_column(String(16), nullable=False)
    source_code: Mapped[str] = mapped_column(String(16), nullable=False)
    note: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = _instant()
    updated_at: Mapped[datetime] = _instant()


class OwnFoodModel(RelationalBase):
    __tablename__ = "food_own_foods"
    __table_args__ = (
        CheckConstraint(
            "unit_milligrams > 0", info={"purpose": "unit_weight_positive"}
        ),
        *_nutrient_checks(),
        *_shared_checks(),
        Index(None, "user_account_id"),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    unit_name: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    energy_calories: Mapped[int | None] = mapped_column(Integer, nullable=True)
    protein_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    carbs_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fat_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fiber_milligrams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = _instant()
    updated_at: Mapped[datetime] = _instant()


class SavedMealModel(RelationalBase):
    __tablename__ = "food_saved_meals"
    __table_args__ = (
        CheckConstraint(
            "jsonb_typeof(items) = 'array'", info={"purpose": "items_is_array"}
        ),
        *_shared_checks(),
        Index(None, "user_account_id"),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    # Always read and written as a whole, so it is one value and not a table.
    items: Mapped[list] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _instant()
    updated_at: Mapped[datetime] = _instant()


class FoodProductModel(RelationalBase):
    """Packaged foods from USDA. Public data, filled by scripts/import_food_products.py."""

    __tablename__ = "food_products"
    __table_args__ = (
        CheckConstraint("gtin ~ '^[0-9]{1,14}$'", info={"purpose": "gtin_digits"}),
        CheckConstraint("length(btrim(name)) > 0", info={"purpose": "name_filled"}),
        *_nutrient_checks(),
        Index(None, "search_vector", postgresql_using="gin"),
    )

    gtin: Mapped[str] = mapped_column(String(14), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    # Small letters, the brand first, so a search for a brand finds its foods first.
    search_text: Mapped[str] = mapped_column(String(160), nullable=False)
    search_vector: Mapped[str] = mapped_column(TSVECTOR, nullable=False)
    picture_code: Mapped[str] = mapped_column(String(16), nullable=False)
    unit_name: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_name_many: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_milligrams: Mapped[int | None] = mapped_column(Integer)
    energy_calories: Mapped[int | None] = mapped_column(Integer)
    protein_milligrams: Mapped[int | None] = mapped_column(Integer)
    carbs_milligrams: Mapped[int | None] = mapped_column(Integer)
    fat_milligrams: Mapped[int | None] = mapped_column(Integer)
    fiber_milligrams: Mapped[int | None] = mapped_column(Integer)
    label_year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
