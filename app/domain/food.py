"""Food rules. What somebody ate, their goals, their own foods and their saved meals.

A food entry keeps the numbers it was saved with, so a better food list never changes the past.
Nutrients are whole numbers for one unit: energy in calories (1 kcal is 1000), the rest in
milligrams. None means unknown, which is never the same as zero.
"""

from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
import re
import unicodedata
from uuid import UUID

RECENT_DAYS = 14
MAX_BACKDATE_DAYS = 31
MAX_RANGE_DAYS = 31
MAX_ENTRIES_A_DAY = 80
MAX_ENTRIES_A_SAVE = 30
MAX_OWN_FOODS = 300
MAX_SAVED_MEALS = 60
MAX_MEAL_ITEMS = 30
MAX_FAVORITES = 200
MAX_QUANTITY_MILLI = 1_000_000
MAX_PRODUCTS = 25
MAX_SEARCH_WORDS = 6
MIN_SEARCH_LETTERS = 3
MAX_UNIT_MILLIGRAMS = 5_000_000
MAX_ENERGY_CALORIES = 10_000_000
MAX_NUTRIENT_MILLIGRAMS = 2_000_000
# A lower calorie goal needs a doctor or a dietitian, so POS does not take it.
CALORIE_GOAL = (1200, 6000)
PROTEIN_GOAL = (20, 300)
FIBER_GOAL = (5, 80)

_REFERENCE = re.compile(r"^(usda|pos|own):[a-z0-9_-]{1,64}$")
_PICTURE = re.compile(r"^[a-z]{2,16}$")


class FoodError(RuntimeError):
    pass


class FoodValidationError(FoodError):
    pass


class FoodNotFoundError(FoodError):
    pass


class FoodConflictError(FoodError):
    """The ID belongs to something else."""


class FoodLimitError(FoodError):
    pass


class FoodGoalsMissingError(FoodError):
    """Goals come first. Nothing is logged before them."""


class FoodUnavailableError(FoodError):
    pass


class FoodDisabledError(FoodError):
    """The off switch: Food is not turned on for this server."""


class Meal(StrEnum):
    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    DINNER = "dinner"
    SNACK = "snack"


class FoodSource(StrEnum):
    """How it was added."""

    SEARCH = "search"
    VOICE = "voice"
    AGAIN = "again"


class NumbersFrom(StrEnum):
    """Where the numbers come from, so an estimate never looks like a measured value."""

    LIST = "list"
    ESTIMATE = "estimate"
    LABEL = "label"
    OWN = "own"


class Avoided(StrEnum):
    """What somebody does not eat. Used for ideas only; it is not an allergy check."""

    MEAT = "meat"
    BEEF = "beef"
    PORK = "pork"
    FISH = "fish"
    EGGS = "eggs"
    DAIRY = "dairy"
    NUTS = "nuts"
    GLUTEN = "gluten"


def search_words(value: str) -> tuple[str, ...]:
    """The words to look for: small letters, no accents, no apostrophes, and "bars" is "bar"."""
    found = re.findall(r"[a-z0-9]+", plain_letters(value))
    return tuple(
        word[:-1] if len(word) > 3 and word.endswith("s") and word[-2] != "s" else word
        for word in found[:MAX_SEARCH_WORDS]
    )


def plain_letters(value: str) -> str:
    """Written the same way in the list and in a search."""
    text = unicodedata.normalize("NFKD", value.lower())
    return "".join(
        char for char in text if not unicodedata.combining(char) and char not in "'’`"
    )


def whole(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise FoodValidationError("Invalid number")
    return value


def words(value: object, longest: int) -> str:
    if type(value) is not str:
        raise FoodValidationError("Invalid text")
    text = " ".join(unicodedata.normalize("NFC", value).split())
    if not 1 <= len(text) <= longest or any(
        unicodedata.category(char)[0] == "C" for char in text
    ):
        raise FoodValidationError("Invalid text")
    return text


@dataclass(frozen=True, slots=True)
class Nutrients:
    energy_calories: int | None
    protein_milligrams: int | None
    carbs_milligrams: int | None
    fat_milligrams: int | None
    fiber_milligrams: int | None

    def checked(self) -> "Nutrients":
        for name in self.__slots__:
            value = getattr(self, name)
            if value is not None:
                whole(
                    value,
                    0,
                    MAX_ENERGY_CALORIES
                    if name == "energy_calories"
                    else MAX_NUTRIENT_MILLIGRAMS,
                )
        return self


@dataclass(frozen=True, slots=True)
class Portion:
    """A food, one unit of it, and how many units."""

    food_reference: str | None
    name: str
    picture: str
    unit_name: str
    unit_name_many: str
    unit_milligrams: int | None
    nutrients: Nutrients
    numbers_from: NumbersFrom
    quantity_milli: int
    is_in_grams: bool

    def checked(self) -> "Portion":
        if self.food_reference is not None and not _REFERENCE.fullmatch(
            self.food_reference
        ):
            raise FoodValidationError("Invalid food")
        if not _PICTURE.fullmatch(self.picture):
            raise FoodValidationError("Invalid picture")
        if self.unit_milligrams is not None:
            whole(self.unit_milligrams, 1, MAX_UNIT_MILLIGRAMS)
        elif self.is_in_grams:
            raise FoodValidationError("Grams need the weight of one unit")
        whole(self.quantity_milli, 1, MAX_QUANTITY_MILLI)
        return replace(
            self,
            name=words(self.name, 80),
            unit_name=words(self.unit_name, 24),
            unit_name_many=words(self.unit_name_many, 24),
            nutrients=self.nutrients.checked(),
            numbers_from=NumbersFrom(self.numbers_from),
        )


@dataclass(frozen=True, slots=True)
class FoodEntry:
    id: UUID
    local_date: date
    meal: Meal
    eaten_minute: int
    portion: Portion
    source: FoodSource
    note: str | None

    def checked(self) -> "FoodEntry":
        whole(self.eaten_minute, 0, 1439)
        note = self.note
        if note is not None:
            note = words(note, 120) if note.strip() else None
        return replace(self, portion=self.portion.checked(), note=note)


@dataclass(frozen=True, slots=True)
class EntryChange:
    entry: FoodEntry
    # A change of something that was deleted on another phone must not bring it back.
    is_new: bool


@dataclass(frozen=True, slots=True)
class FoodSettings:
    calorie_goal: int
    protein_goal_grams: int
    fiber_goal_grams: int
    are_calories_hidden: bool = False
    avoided: tuple[Avoided, ...] = ()
    favorites: tuple[str, ...] = ()

    def checked(self) -> "FoodSettings":
        whole(self.calorie_goal, *CALORIE_GOAL)
        whole(self.protein_goal_grams, *PROTEIN_GOAL)
        whole(self.fiber_goal_grams, *FIBER_GOAL)
        if (
            len(set(self.avoided)) != len(self.avoided)
            or len(set(self.favorites)) != len(self.favorites)
            or len(self.favorites) > MAX_FAVORITES
            or not all(_REFERENCE.fullmatch(one) for one in self.favorites)
        ):
            raise FoodValidationError("Invalid settings")
        return self


@dataclass(frozen=True, slots=True)
class FoodProduct:
    """A packaged food from the public USDA list. The same for everybody, owned by nobody."""

    gtin: str
    name: str
    picture: str
    unit_name: str
    unit_name_many: str
    unit_milligrams: int | None
    nutrients: Nutrients
    label_year: int

    @property
    def reference(self) -> str:
        return f"usda:gtin-{self.gtin}"


@dataclass(frozen=True, slots=True)
class OwnFood:
    id: UUID
    name: str
    unit_name: str
    unit_milligrams: int | None
    nutrients: Nutrients

    def checked(self) -> "OwnFood":
        if self.unit_milligrams is not None:
            whole(self.unit_milligrams, 1, MAX_UNIT_MILLIGRAMS)
        return replace(
            self,
            name=words(self.name, 80),
            unit_name=words(self.unit_name, 24),
            nutrients=self.nutrients.checked(),
        )


@dataclass(frozen=True, slots=True)
class SavedMeal:
    id: UUID
    name: str
    items: tuple[Portion, ...]

    def checked(self) -> "SavedMeal":
        if not 1 <= len(self.items) <= MAX_MEAL_ITEMS:
            raise FoodValidationError("Invalid meal")
        return replace(
            self,
            name=words(self.name, 40),
            items=tuple(item.checked() for item in self.items),
        )


@dataclass(frozen=True, slots=True)
class FoodOverview:
    today: date
    settings: FoodSettings | None
    # The last 14 days and today, oldest first. Enough for the week, "again" and yesterday.
    entries: tuple[FoodEntry, ...]
    own_foods: tuple[OwnFood, ...]
    saved_meals: tuple[SavedMeal, ...]
