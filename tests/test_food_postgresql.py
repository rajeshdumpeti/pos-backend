"""Food against real PostgreSQL. Destructive, so guarded to the local pos_test database."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import os
from uuid import uuid4

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from pydantic import SecretStr
import pytest
from sqlalchemy import delete, func, inspect, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.food import FoodService
from app.domain.food import (
    Avoided,
    EntryChange,
    FoodConflictError,
    FoodEntry,
    FoodNotFoundError,
    FoodSettings,
    FoodSource,
    Meal,
    NumbersFrom,
    Nutrients,
    OwnFood,
    Portion,
    SavedMeal,
)
from app.infrastructure.authentication.models import UserAccountModel
from app.infrastructure.database import create_database_engine, dispose_database_engine
from app.infrastructure.food import SqlAlchemyFoodUnitOfWork
from app.infrastructure.food_models import (
    FoodEntryModel,
    FoodSettingsModel,
    OwnFoodModel,
    SavedMealModel,
)
from app.infrastructure.profile import SqlAlchemyProfileRepository
from app.infrastructure.relational import RELATIONAL_METADATA
from app.infrastructure.review import SqlAlchemyReviewRepository
from tests.postgresql_support import (
    bind_alembic_to_test_database,
    upgrade_test_database,
)
from scripts.import_food_products import save as save_products
from tests.test_onboarding_postgresql import _active_account

TEST_URL = os.environ.get("POS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    TEST_URL is None, reason="authorized PostgreSQL test URL not configured"
)
RID, ZONE, TODAY = "food-postgres", "America/New_York", date(2027, 1, 18)
GOALS = FoodSettings(2000, 110, 28, True, (Avoided.PORK,), ("usda:1",))
MODELS = (FoodEntryModel, FoodSettingsModel, OwnFoodModel, SavedMealModel)
PORTION = Portion(
    "usda:171287",
    "Egg",
    "egg",
    "egg",
    "eggs",
    50_000,
    Nutrients(72_000, 6_300, 400, 4_800, None),
    NumbersFrom.LIST,
    2000,
    False,
)


class Clock:
    now = datetime(2027, 1, 18, 17, tzinfo=UTC)

    def __call__(self):
        return self.now


@pytest.fixture(scope="module")
def engine():
    assert TEST_URL is not None
    upgrade_test_database(TEST_URL)
    value = create_database_engine(SecretStr(TEST_URL))
    try:
        yield value
    finally:
        dispose_database_engine(value)


@pytest.fixture(autouse=True)
def empty_tables(engine):
    names = ", ".join(f'"{name}"' for name in RELATIONAL_METADATA.tables)

    def clean():
        with engine.begin() as connection:
            connection.execute(text(f"TRUNCATE TABLE {names} CASCADE"))

    clean()
    yield
    clean()


@pytest.fixture
def food(engine):
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
    value = FoodService(
        lambda request_id: SqlAlchemyFoodUnitOfWork(factory, request_id=request_id),
        clock=Clock(),
    )
    value.testing_clock = value._clock
    return value


@pytest.fixture
def account(engine, food):
    value = _active_account(engine)
    food.save_settings(value, GOALS, RID)
    return value


def eaten(name="Egg", **values):
    return FoodEntry(
        **{
            "id": uuid4(),
            "local_date": TODAY,
            "meal": Meal.BREAKFAST,
            "eaten_minute": 490,
            "portion": replace(PORTION, name=name),
            "source": FoodSource.VOICE,
            "note": None,
            **values,
        }
    )


def save(food, account, *entries, new=True):
    changes = tuple(EntryChange(one, new) for one in entries)
    return food.save_entries(account, changes, ZONE, RID)


def rows(engine):
    with Session(engine) as session:
        return [
            session.scalar(select(func.count()).select_from(model)) for model in MODELS
        ]


def test_everything_comes_back_exactly_as_it_was_saved(food, account):
    entries = [eaten(name) for name in ("Toast", "Egg", "Coffee", "Apple")]
    save(food, account, *entries)
    own = OwnFood(uuid4(), "Soup", "bowl", None, PORTION.nutrients)
    meal = SavedMeal(uuid4(), "Breakfast", (PORTION, replace(PORTION, name="Toast")))
    food.save_own_food(account, own, RID)
    food.save_meal(account, meal, RID)
    view = food.overview(account, ZONE, RID)
    assert view.settings == GOALS
    # In the order they were said.
    assert view.entries == tuple(entries)
    assert (view.own_foods, view.saved_meals) == ((own,), (meal,))


def test_a_change_moves_food_and_a_deleted_one_stays_deleted(food, account, engine):
    entry = eaten()
    save(food, account, entry)
    food.testing_clock.now += timedelta(minutes=5)
    later = replace(
        entry,
        local_date=TODAY - timedelta(days=20),
        meal=Meal.DINNER,
        portion=replace(PORTION, quantity_milli=1500, is_in_grams=True),
        note="ate out",
    )
    save(food, account, later, new=False)
    assert food.overview(account, ZONE, RID).entries == ()
    assert food.days(account, later.local_date, TODAY, RID) == (later,)
    # A phone whose clock moved back can still save.
    food.testing_clock.now -= timedelta(hours=5)
    save(food, account, entry, new=False)
    food.delete_entry(account, entry.id, RID)
    with pytest.raises(FoodNotFoundError):
        save(food, account, later, new=False)
    assert rows(engine)[0] == 0


def test_the_same_meal_sent_by_eight_requests_at_once_is_saved_once(
    food, account, engine
):
    entries = [eaten(), eaten("Toast")]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: save(food, account, *entries), range(8)))
    assert rows(engine)[0] == 2


def test_accounts_are_apart_and_deleting_one_removes_its_food(food, account, engine):
    other = _active_account(engine)
    food.save_settings(other, GOALS, RID)
    entry = eaten()
    own = OwnFood(uuid4(), "Soup", "bowl", None, PORTION.nutrients)
    meal = SavedMeal(uuid4(), "Breakfast", (PORTION,))
    save(food, account, entry)
    food.save_own_food(account, own, RID)
    food.save_meal(account, meal, RID)
    for attempt in (
        lambda: save(food, other, entry),
        lambda: food.save_own_food(other, replace(own, name="Taken"), RID),
        lambda: food.save_meal(other, replace(meal, name="Taken"), RID),
    ):
        with pytest.raises(FoodConflictError):
            attempt()
    food.delete_entry(other, entry.id, RID)
    food.delete_own_food(other, own.id, RID)
    food.delete_meal(other, meal.id, RID)
    food.delete_all(other, RID)
    view = food.overview(account, ZONE, RID)
    assert (view.entries, view.own_foods, view.saved_meals) == (
        (entry,),
        (own,),
        (meal,),
    )
    assert food.overview(other, ZONE, RID).settings is None
    with engine.begin() as connection:
        connection.execute(
            delete(UserAccountModel).where(UserAccountModel.id == account)
        )
    assert rows(engine) == [0, 0, 0, 0]


@pytest.mark.parametrize(
    "values",
    [
        {"meal_code": "brunch"},
        {"eaten_minute": 1440},
        {"quantity_milli": 0},
        {"fat_milligrams": -1},
        {"name": " "},
        {"unit_milligrams": None, "is_in_grams": True},
    ],
)
def test_the_database_refuses_impossible_food(food, account, engine, values):
    save(food, account, eaten())
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(update(FoodEntryModel).values(**values))


def test_the_database_refuses_a_calorie_goal_that_is_too_low(account, engine):
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(update(FoodSettingsModel).values(calorie_goal=1199))


def test_migration_matches_the_model_and_can_be_reverted(engine):
    def differences():
        with engine.connect() as connection:
            return compare_metadata(
                MigrationContext.configure(connection), RELATIONAL_METADATA
            )

    assert differences() == []
    before = set(inspect(engine).get_table_names())
    with bind_alembic_to_test_database(TEST_URL):
        command.downgrade(Config("alembic.ini"), "0018_onboarding_about_you")
        left = set(inspect(engine).get_table_names())
        command.upgrade(Config("alembic.ini"), "head")
    assert before - left >= {model.__tablename__ for model in MODELS}
    assert differences() == []


def test_packaged_foods_are_replaced_all_at_once_and_found_by_brand(engine, food):
    def product(gtin, name, search, fiber=1_000):
        numbers = (210_000, 20_000, 20_000, 7_800, fiber)
        return (gtin, name, search, "bar", "bar", "bars", 60_000, *numbers, 2023)

    def fill(*rows):
        with engine.connect() as connection:
            driver = connection.connection.driver_connection
            save_products(driver, list(rows))
            driver.commit()

    fill(product("9", "Old", "old bar"))
    fill(
        product("1", "Bar for a Quest (Other)", "other bar for a quest"),
        product(
            "2", "Protein Bar, Rocky Road (Quest)", "quest protein bar, rocky road"
        ),
        product("3", "S'mores (Reese's)", "reeses smores", None),
        product("4", "Bar (Kinder)", "kinder bar"),
        product("5", "Fruit and Nut Bars (Kind)", "kind fruit and nut bars"),
    )
    names = lambda text: [one.name for one in food.products(text, RID)]  # noqa: E731
    assert names("quest BARS") == [
        "Protein Bar, Rocky Road (Quest)",
        "Bar for a Quest (Other)",
    ]
    assert set(names("que")) == set(names("quest"))
    [smores] = food.products("Reese's", RID)
    assert smores.nutrients.fiber_milligrams is None
    assert names("kind bar") == ["Fruit and Nut Bars (Kind)", "Bar (Kinder)"]
    assert names("old") == []
    assert names("quest | old:* & !bar") == []

    # A broken row changes nothing.
    with pytest.raises(Exception):  # noqa: B017
        fill(product("x", "Broken", "broken"))
    assert len(names("quest")) == 2


def test_other_parts_know_the_days_with_food(engine, food):
    account, other = _active_account(engine), _active_account(engine)
    food.save_settings(account, GOALS, RID)
    first = TODAY - timedelta(days=8)
    # Two foods on one day are one day.
    save(food, account, eaten(local_date=first), eaten(local_date=first), eaten())
    with Session(engine) as session:
        profile = SqlAlchemyProfileRepository(session)
        assert profile.summary(account).food_days == 2
        assert profile.summary(other).food_days == 0
        review = SqlAlchemyReviewRepository(session)
        assert review.has_records_before(account, TODAY) is True
        assert review.has_records_before(account, first) is False
        assert review.has_records_before(other, TODAY) is False
