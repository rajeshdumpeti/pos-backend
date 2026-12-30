"""Closed HTTP contracts for Food v1.

Nutrients are whole numbers for one unit: energy in calories (1 kcal is 1000 calories), the rest in
milligrams. null means unknown, which is never the same as zero.
"""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool

from app.api.planning_schemas import ClosedSchema
from app.domain.food import (
    CALORIE_GOAL,
    FIBER_GOAL,
    MAX_ENERGY_CALORIES,
    MAX_ENTRIES_A_SAVE,
    MAX_FAVORITES,
    MAX_MEAL_ITEMS,
    MAX_NUTRIENT_MILLIGRAMS,
    MAX_QUANTITY_MILLI,
    MAX_UNIT_MILLIGRAMS,
    PROTEIN_GOAL,
    Avoided,
    EntryChange,
    FoodEntry,
    FoodOverview,
    FoodProduct,
    FoodSettings,
    FoodSource,
    Meal,
    NumbersFrom,
    Nutrients,
    OwnFood,
    Portion,
    SavedMeal,
)

Timezone = Annotated[str, Field(min_length=1, max_length=128, strict=True)]
Reference = Annotated[
    str, Field(pattern=r"^(usda|pos|own):[a-z0-9_-]{1,64}$", strict=True)
]
Name = Annotated[str, Field(min_length=1, max_length=80, strict=True)]
Unit = Annotated[str, Field(min_length=1, max_length=24, strict=True)]
UnitWeight = Annotated[int, Field(ge=1, le=MAX_UNIT_MILLIGRAMS, strict=True)]
Energy = Annotated[int, Field(ge=0, le=MAX_ENERGY_CALORIES, strict=True)]
Weight = Annotated[int, Field(ge=0, le=MAX_NUTRIENT_MILLIGRAMS, strict=True)]


class FoodTimezoneQuery(ClosedSchema):
    timezone: Timezone


class FoodDaysQuery(ClosedSchema):
    start_date: date
    end_date: date


class FoodNutrients(ClosedSchema):
    energy_calories: Energy | None
    protein_milligrams: Weight | None
    carbs_milligrams: Weight | None
    fat_milligrams: Weight | None
    fiber_milligrams: Weight | None

    def to_domain(self) -> Nutrients:
        return Nutrients(**self.model_dump())


class FoodProductSearch(ClosedSchema):
    text: str = Field(min_length=1, max_length=60, strict=True)


class FoodProductSchema(ClosedSchema):
    """One packaged food. The numbers are for one unit and come from an older or newer label."""

    food_reference: Reference
    name: Name
    picture: str = Field(pattern=r"^[a-z]{2,16}$", strict=True)
    unit_name: Unit
    unit_name_many: Unit
    unit_milligrams: UnitWeight | None
    nutrients: FoodNutrients
    label_year: int = Field(ge=2000, le=2100, strict=True)


class FoodProductsResponse(ClosedSchema):
    contract_version: Literal["1.0"] = "1.0"
    products: list[FoodProductSchema]

    @classmethod
    def build(cls, products: tuple[FoodProduct, ...]) -> "FoodProductsResponse":
        return cls(
            products=[
                FoodProductSchema(
                    food_reference=one.reference,
                    name=one.name,
                    picture=one.picture,
                    unit_name=one.unit_name,
                    unit_name_many=one.unit_name_many,
                    unit_milligrams=one.unit_milligrams,
                    nutrients=FoodNutrients.model_validate(one.nutrients),
                    label_year=one.label_year,
                )
                for one in products
            ]
        )


class FoodPortion(ClosedSchema):
    food_reference: Reference | None
    name: Name
    picture: str = Field(pattern=r"^[a-z]{2,16}$", strict=True)
    unit_name: Unit
    unit_name_many: Unit
    unit_milligrams: UnitWeight | None
    nutrients: FoodNutrients
    numbers_from: NumbersFrom
    quantity_milli: int = Field(ge=1, le=MAX_QUANTITY_MILLI, strict=True)
    is_in_grams: StrictBool

    def to_domain(self) -> Portion:
        return Portion(
            **{
                name: getattr(self, name)
                for name in type(self).model_fields
                if name != "nutrients"
            },
            nutrients=self.nutrients.to_domain(),
        )


class FoodEntrySchema(ClosedSchema):
    id: UUID
    local_date: date
    meal: Meal
    eaten_minute: int = Field(
        ge=0, le=1439, strict=True, description="Minute of the person's own day."
    )
    portion: FoodPortion
    source: FoodSource
    note: str | None = Field(max_length=120)


class FoodEntryChangeSchema(FoodEntrySchema):
    is_new: StrictBool = Field(
        description="false changes what is there. It never brings back deleted food."
    )

    def to_domain(self) -> EntryChange:
        return EntryChange(
            FoodEntry(
                self.id,
                self.local_date,
                self.meal,
                self.eaten_minute,
                self.portion.to_domain(),
                self.source,
                self.note,
            ),
            self.is_new,
        )


class SaveFoodEntriesRequest(ClosedSchema):
    timezone: Timezone
    entries: list[FoodEntryChangeSchema] = Field(
        min_length=1, max_length=MAX_ENTRIES_A_SAVE
    )


class FoodEntriesResponse(ClosedSchema):
    contract_version: Literal["1.0"] = "1.0"
    entries: list[FoodEntrySchema]

    @classmethod
    def build(cls, entries: tuple[FoodEntry, ...]) -> "FoodEntriesResponse":
        return cls(entries=[FoodEntrySchema.model_validate(one) for one in entries])


class FoodSettingsSchema(ClosedSchema):
    calorie_goal: int = Field(ge=CALORIE_GOAL[0], le=CALORIE_GOAL[1], strict=True)
    protein_goal_grams: int = Field(ge=PROTEIN_GOAL[0], le=PROTEIN_GOAL[1], strict=True)
    fiber_goal_grams: int = Field(ge=FIBER_GOAL[0], le=FIBER_GOAL[1], strict=True)
    are_calories_hidden: StrictBool
    avoided: list[Avoided] = Field(
        max_length=len(Avoided), description="For ideas only. Not an allergy check."
    )
    favorites: list[Reference] = Field(max_length=MAX_FAVORITES)

    def to_domain(self) -> FoodSettings:
        return FoodSettings(
            **{
                **self.model_dump(),
                "avoided": tuple(self.avoided),
                "favorites": tuple(self.favorites),
            }
        )


class OwnFoodBody(ClosedSchema):
    name: Name
    unit_name: Unit
    unit_milligrams: UnitWeight | None
    nutrients: FoodNutrients

    def to_domain(self, food_id: UUID) -> OwnFood:
        return OwnFood(
            food_id,
            self.name,
            self.unit_name,
            self.unit_milligrams,
            self.nutrients.to_domain(),
        )


class OwnFoodSchema(OwnFoodBody):
    id: UUID


class SavedMealBody(ClosedSchema):
    name: str = Field(min_length=1, max_length=40, strict=True)
    items: list[FoodPortion] = Field(min_length=1, max_length=MAX_MEAL_ITEMS)

    def to_domain(self, meal_id: UUID) -> SavedMeal:
        return SavedMeal(
            meal_id, self.name, tuple(item.to_domain() for item in self.items)
        )


class SavedMealSchema(SavedMealBody):
    id: UUID


class FoodResponse(ClosedSchema):
    contract_version: Literal["1.0"] = "1.0"
    local_date: date
    settings: FoodSettingsSchema | None = Field(
        description="null until the person set the goals. Nothing is logged before that."
    )
    entries: list[FoodEntrySchema]
    own_foods: list[OwnFoodSchema]
    saved_meals: list[SavedMealSchema]

    @classmethod
    def build(cls, view: FoodOverview) -> "FoodResponse":
        return cls(
            local_date=view.today,
            settings=view.settings and FoodSettingsSchema.model_validate(view.settings),
            entries=FoodEntriesResponse.build(view.entries).entries,
            own_foods=[OwnFoodSchema.model_validate(one) for one in view.own_foods],
            saved_meals=[
                SavedMealSchema.model_validate(one) for one in view.saved_meals
            ],
        )
