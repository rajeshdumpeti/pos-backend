"""Food use cases. Every operation is scoped to the authenticated account.

Every change can be repeated safely. The phone may keep food until it has a signal again and may
send it more than once, so the same request again answers with what is already there.
"""

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from app.domain.food import (
    MAX_BACKDATE_DAYS,
    MAX_ENTRIES_A_DAY,
    MAX_ENTRIES_A_SAVE,
    MAX_OWN_FOODS,
    MAX_RANGE_DAYS,
    MAX_SAVED_MEALS,
    MIN_SEARCH_LETTERS,
    RECENT_DAYS,
    EntryChange,
    FoodConflictError,
    FoodEntry,
    FoodGoalsMissingError,
    FoodLimitError,
    FoodNotFoundError,
    FoodOverview,
    FoodProduct,
    FoodSettings,
    FoodValidationError,
    OwnFood,
    SavedMeal,
    search_words,
)
from app.domain.planning import PlanValidationError, timezone_info, utc


class FoodRepository(Protocol):
    def lock_account(self, account_id: UUID) -> None: ...
    def settings(self, account_id: UUID) -> FoodSettings | None: ...
    def save_settings(
        self, account_id: UUID, settings: FoodSettings, now: datetime
    ) -> None: ...
    def entries(self, account_id: UUID, start: date, end: date) -> list[FoodEntry]: ...
    def entries_by_id(
        self, account_id: UUID, ids: Iterable[UUID]
    ) -> list[FoodEntry]: ...
    def taken_entry_ids(
        self, account_id: UUID, ids: Iterable[UUID]
    ) -> frozenset[UUID]: ...
    def counts(self, account_id: UUID, days: Iterable[date]) -> dict[date, int]: ...
    def save_entries(
        self, account_id: UUID, entries: Iterable[FoodEntry], now: datetime
    ) -> None: ...
    def delete_entry(self, account_id: UUID, entry_id: UUID) -> None: ...
    def delete_all(self, account_id: UUID) -> None: ...
    def own_foods(self, account_id: UUID) -> list[OwnFood]: ...
    def save_own_food(self, account_id: UUID, food: OwnFood, now: datetime) -> bool: ...
    def delete_own_food(self, account_id: UUID, food_id: UUID) -> None: ...
    def saved_meals(self, account_id: UUID) -> list[SavedMeal]: ...
    def save_meal(self, account_id: UUID, meal: SavedMeal, now: datetime) -> bool: ...
    def delete_meal(self, account_id: UUID, meal_id: UUID) -> None: ...
    def products(self, words: tuple[str, ...]) -> list[FoodProduct]: ...


class FoodUnitOfWork(Protocol):
    @property
    def food(self) -> FoodRepository: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...
    def commit(self) -> None: ...


class FoodDiagnostic(Protocol):
    def emit(self, operation: str, request_id: str) -> None: ...


class FoodService:
    def __init__(
        self,
        unit_of_work: Callable[[str], FoodUnitOfWork],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        diagnostic: FoodDiagnostic | None = None,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._diagnostic = diagnostic

    def _emit(self, operation: str, request_id: str) -> None:
        if self._diagnostic is not None:
            self._diagnostic.emit(operation, request_id)

    def _today(self, timezone: str) -> date:
        try:
            return utc(self._clock()).astimezone(timezone_info(timezone)).date()
        except PlanValidationError:
            raise FoodValidationError("Invalid timezone") from None

    def overview(
        self, account_id: UUID, timezone: str, request_id: str
    ) -> FoodOverview:
        today = self._today(timezone)
        with self._unit_of_work(request_id) as work:
            store = work.food
            return FoodOverview(
                today,
                store.settings(account_id),
                # One day ahead, for a phone whose clock is a little wrong or who just flew.
                tuple(
                    store.entries(
                        account_id,
                        today - timedelta(days=RECENT_DAYS),
                        today + timedelta(days=1),
                    )
                ),
                tuple(store.own_foods(account_id)),
                tuple(store.saved_meals(account_id)),
            )

    def days(
        self, account_id: UUID, start: date, end: date, request_id: str
    ) -> tuple[FoodEntry, ...]:
        if not 0 <= (end - start).days < MAX_RANGE_DAYS:
            raise FoodValidationError("Invalid days")
        with self._unit_of_work(request_id) as work:
            return tuple(work.food.entries(account_id, start, end))

    def products(self, text: str, request_id: str) -> tuple[FoodProduct, ...]:
        """Packaged foods. The words are used once and never stored or logged."""
        words = search_words(text)
        if not any(len(word) >= MIN_SEARCH_LETTERS for word in words):
            return ()
        with self._unit_of_work(request_id) as work:
            return tuple(work.food.products(words))

    def save_settings(
        self, account_id: UUID, settings: FoodSettings, request_id: str
    ) -> FoodSettings:
        settings = settings.checked()
        with self._unit_of_work(request_id) as work:
            work.food.save_settings(account_id, settings, utc(self._clock()))
            work.commit()
        self._emit("food_settings_save", request_id)
        return settings

    def save_entries(
        self,
        account_id: UUID,
        changes: tuple[EntryChange, ...],
        timezone: str,
        request_id: str,
    ) -> tuple[FoodEntry, ...]:
        """All together or none, so half a meal is never saved."""
        today = self._today(timezone)
        entries = tuple(change.entry.checked() for change in changes)
        ids = [entry.id for entry in entries]
        if not 1 <= len(entries) <= MAX_ENTRIES_A_SAVE or len(set(ids)) != len(ids):
            raise FoodValidationError("Invalid entries")
        oldest = today - timedelta(days=MAX_BACKDATE_DAYS)
        if any(
            not oldest <= entry.local_date <= today + timedelta(days=1)
            for entry in entries
        ):
            raise FoodValidationError("Invalid date")
        with self._unit_of_work(request_id) as work:
            store = work.food
            store.lock_account(account_id)
            if store.settings(account_id) is None:
                raise FoodGoalsMissingError("Goals come first")
            if store.taken_entry_ids(account_id, ids):
                raise FoodConflictError("Food conflicts")
            current = {
                entry.id: entry for entry in store.entries_by_id(account_id, ids)
            }
            if any(
                not change.is_new and change.entry.id not in current
                for change in changes
            ):
                raise FoodNotFoundError("Food not found")
            changed = [entry for entry in entries if current.get(entry.id) != entry]
            added = Counter(entry.local_date for entry in changed)
            added.subtract(
                current[entry.id].local_date for entry in changed if entry.id in current
            )
            there = store.counts(account_id, added)
            if any(
                more > 0 and there.get(day, 0) + more > MAX_ENTRIES_A_DAY
                for day, more in added.items()
            ):
                raise FoodLimitError("Too much food on this day")
            if changed:
                store.save_entries(account_id, changed, utc(self._clock()))
                work.commit()
        self._emit("food_entries_save", request_id)
        return entries

    def delete_entry(self, account_id: UUID, entry_id: UUID, request_id: str) -> None:
        """Deleting something that is gone already is fine: that is what was asked for."""
        with self._unit_of_work(request_id) as work:
            work.food.delete_entry(account_id, entry_id)
            work.commit()
        self._emit("food_entry_delete", request_id)

    def delete_all(self, account_id: UUID, request_id: str) -> None:
        """Everything about food, also the goals. Food starts again from the beginning."""
        with self._unit_of_work(request_id) as work:
            work.food.lock_account(account_id)
            work.food.delete_all(account_id)
            work.commit()
        self._emit("food_delete_all", request_id)

    def save_own_food(
        self, account_id: UUID, food: OwnFood, request_id: str
    ) -> OwnFood:
        food = food.checked()
        with self._unit_of_work(request_id) as work:
            store = work.food
            store.lock_account(account_id)
            existing = {one.id for one in store.own_foods(account_id)}
            if food.id not in existing and len(existing) >= MAX_OWN_FOODS:
                raise FoodLimitError("Too many own foods")
            if not store.save_own_food(account_id, food, utc(self._clock())):
                raise FoodConflictError("Food conflicts")
            work.commit()
        self._emit("food_own_save", request_id)
        return food

    def delete_own_food(self, account_id: UUID, food_id: UUID, request_id: str) -> None:
        """What was eaten keeps its own numbers, so no day changes."""
        with self._unit_of_work(request_id) as work:
            work.food.delete_own_food(account_id, food_id)
            work.commit()
        self._emit("food_own_delete", request_id)

    def save_meal(
        self, account_id: UUID, meal: SavedMeal, request_id: str
    ) -> SavedMeal:
        meal = meal.checked()
        with self._unit_of_work(request_id) as work:
            store = work.food
            store.lock_account(account_id)
            existing = {one.id for one in store.saved_meals(account_id)}
            if meal.id not in existing and len(existing) >= MAX_SAVED_MEALS:
                raise FoodLimitError("Too many saved meals")
            if not store.save_meal(account_id, meal, utc(self._clock())):
                raise FoodConflictError("Food conflicts")
            work.commit()
        self._emit("food_meal_save", request_id)
        return meal

    def delete_meal(self, account_id: UUID, meal_id: UUID, request_id: str) -> None:
        with self._unit_of_work(request_id) as work:
            work.food.delete_meal(account_id, meal_id)
            work.commit()
        self._emit("food_meal_delete", request_id)
