"""Food routes. Thin: authentication, the off switch and the contract."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import documented_errors
from app.api.food_schemas import (
    FoodDaysQuery,
    FoodEntriesResponse,
    FoodProductSearch,
    FoodProductsResponse,
    FoodResponse,
    FoodSettingsSchema,
    FoodTimezoneQuery,
    OwnFoodBody,
    OwnFoodSchema,
    SavedMealBody,
    SavedMealSchema,
    SaveFoodEntriesRequest,
)
from app.api.routes.onboarding import require_completed_onboarding
from app.application.food import FoodService
from app.application.onboarding import OnboardingDependencyUnavailableError
from app.application.session_lifecycle import AuthenticationRequiredError
from app.core import get_request_id
from app.domain.food import FoodDisabledError, FoodUnavailableError
from app.domain.onboarding import OnboardingState

PREFIX = "/api/v1/food"
READ = documented_errors(401, 403, 404, 422, 500, 503)
WRITE = documented_errors(401, 403, 404, 409, 422, 500, 503)


def create_food_router(
    food: FoodService | None, onboarding, sessions, *, enabled: bool
) -> APIRouter:
    router = APIRouter(tags=["Food"])
    if onboarding is not None and sessions is not None:
        gate = require_completed_onboarding(onboarding, sessions)
    else:
        bearer = HTTPBearer(auto_error=False)

        def gate(
            request: Request,
            credentials: HTTPAuthorizationCredentials | None = Security(bearer),
        ) -> OnboardingState:
            if credentials is None:
                raise AuthenticationRequiredError("Authentication is required")
            raise OnboardingDependencyUnavailableError(
                "Product dependencies are unavailable"
            )

    State = Annotated[OnboardingState, Depends(gate)]

    def service(_state: State) -> FoodService:
        # The off switch is checked after sign-in, so it tells strangers nothing.
        if not enabled:
            raise FoodDisabledError("Food is not enabled")
        if food is None:
            raise FoodUnavailableError("Food dependencies are unavailable")
        return food

    Service = Annotated[FoodService, Depends(service)]

    @router.get(
        PREFIX,
        operation_id="get_food",
        response_model=FoodResponse,
        responses=READ,
        summary="Read the goals, the last 14 days, own foods and saved meals",
        description="Food contract 1.0. The timezone decides what today is.",
    )
    def get(
        request: Request,
        query: Annotated[FoodTimezoneQuery, Query()],
        state: State,
        food: Service,
    ) -> FoodResponse:
        return FoodResponse.build(
            food.overview(
                state.user_account_id, query.timezone, get_request_id(request)
            )
        )

    @router.delete(
        PREFIX,
        operation_id="delete_food",
        status_code=204,
        responses=READ,
        summary="Delete everything about food, also the goals",
    )
    def delete_all(request: Request, state: State, food: Service) -> Response:
        food.delete_all(state.user_account_id, get_request_id(request))
        return Response(status_code=204)

    @router.post(
        PREFIX + "/products/search",
        operation_id="search_food_products",
        response_model=FoodProductsResponse,
        responses=READ,
        summary="Search packaged foods by name and brand",
        description=(
            "At most 25, for words of 3 letters or more. A POST, so the words never "
            "land in an address or an access log. Nothing is stored."
        ),
    )
    def search_products(
        payload: FoodProductSearch, request: Request, _state: State, food: Service
    ) -> FoodProductsResponse:
        return FoodProductsResponse.build(
            food.products(payload.text, get_request_id(request))
        )

    @router.get(
        PREFIX + "/entries",
        operation_id="list_food_entries",
        response_model=FoodEntriesResponse,
        responses=READ,
        summary="Read what was eaten on up to 31 days",
    )
    def days(
        request: Request,
        query: Annotated[FoodDaysQuery, Query()],
        state: State,
        food: Service,
    ) -> FoodEntriesResponse:
        return FoodEntriesResponse.build(
            food.days(
                state.user_account_id,
                query.start_date,
                query.end_date,
                get_request_id(request),
            )
        )

    @router.put(
        PREFIX + "/entries",
        operation_id="save_food_entries",
        response_model=FoodEntriesResponse,
        responses=WRITE,
        summary="Add or change food, all together or none",
        description=(
            "The phone makes the IDs, so sending the same food twice saves it once. "
            "Days go back 31 days at most. 409 food_goals_missing before the goals are "
            "set, 404 food_entry_not_found when a change is for deleted food."
        ),
    )
    def save_entries(
        payload: SaveFoodEntriesRequest, request: Request, state: State, food: Service
    ) -> FoodEntriesResponse:
        return FoodEntriesResponse.build(
            food.save_entries(
                state.user_account_id,
                tuple(one.to_domain() for one in payload.entries),
                payload.timezone,
                get_request_id(request),
            )
        )

    @router.delete(
        PREFIX + "/entries/{entry_id}",
        operation_id="delete_food_entry",
        status_code=204,
        responses=READ,
        summary="Delete one food. Repeating it is safe",
    )
    def delete_entry(
        entry_id: UUID, request: Request, state: State, food: Service
    ) -> Response:
        food.delete_entry(state.user_account_id, entry_id, get_request_id(request))
        return Response(status_code=204)

    @router.put(
        PREFIX + "/settings",
        operation_id="save_food_settings",
        response_model=FoodSettingsSchema,
        responses=WRITE,
        summary="Save the goals and what the person does not eat",
        description="A calorie goal under 1,200 is refused: it needs a doctor.",
    )
    def save_settings(
        payload: FoodSettingsSchema, request: Request, state: State, food: Service
    ) -> FoodSettingsSchema:
        return FoodSettingsSchema.model_validate(
            food.save_settings(
                state.user_account_id, payload.to_domain(), get_request_id(request)
            )
        )

    @router.put(
        PREFIX + "/own-foods/{food_id}",
        operation_id="save_own_food",
        response_model=OwnFoodSchema,
        responses=WRITE,
        summary="Save a food with the person's own numbers",
    )
    def save_own_food(
        food_id: UUID,
        payload: OwnFoodBody,
        request: Request,
        state: State,
        food: Service,
    ) -> OwnFoodSchema:
        return OwnFoodSchema.model_validate(
            food.save_own_food(
                state.user_account_id,
                payload.to_domain(food_id),
                get_request_id(request),
            )
        )

    @router.delete(
        PREFIX + "/own-foods/{food_id}",
        operation_id="delete_own_food",
        status_code=204,
        responses=READ,
        summary="Delete an own food. Days that have it stay as they are",
    )
    def delete_own_food(
        food_id: UUID, request: Request, state: State, food: Service
    ) -> Response:
        food.delete_own_food(state.user_account_id, food_id, get_request_id(request))
        return Response(status_code=204)

    @router.put(
        PREFIX + "/meals/{meal_id}",
        operation_id="save_food_meal",
        response_model=SavedMealSchema,
        responses=WRITE,
        summary="Save a meal to add it with one tap later",
    )
    def save_meal(
        meal_id: UUID,
        payload: SavedMealBody,
        request: Request,
        state: State,
        food: Service,
    ) -> SavedMealSchema:
        return SavedMealSchema.model_validate(
            food.save_meal(
                state.user_account_id,
                payload.to_domain(meal_id),
                get_request_id(request),
            )
        )

    @router.delete(
        PREFIX + "/meals/{meal_id}",
        operation_id="delete_food_meal",
        status_code=204,
        responses=READ,
        summary="Delete a saved meal. Days that have it stay as they are",
    )
    def delete_meal(
        meal_id: UUID, request: Request, state: State, food: Service
    ) -> Response:
        food.delete_meal(state.user_account_id, meal_id, get_request_id(request))
        return Response(status_code=204)

    return router
