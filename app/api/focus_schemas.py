"""Closed HTTP contracts for Focus v1."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from app.api.planning_schemas import ClosedSchema
from app.domain.focus import (
    HISTORY_DAYS,
    MAX_LISTED,
    MAX_PLANNED_MINUTES,
    MAX_SECONDS,
    MIN_SECONDS,
    RECENT_TITLES,
    TITLE_LIMIT,
    FocusIntent,
    FocusView,
)

Timezone = Annotated[str, Field(min_length=1, max_length=128, strict=True)]


class FocusTimezoneQuery(ClosedSchema):
    timezone: Timezone


class SaveFocusRoundRequest(ClosedSchema):
    timezone: Timezone
    title: Annotated[str, Field(max_length=TITLE_LIMIT, strict=True)] | None = None
    plan_item_id: UUID | None = None
    local_date: date
    started_at: AwareDatetime
    ended_at: AwareDatetime
    focused_seconds: int = Field(ge=MIN_SECONDS, le=MAX_SECONDS, strict=True)
    planned_minutes: int = Field(ge=1, le=MAX_PLANNED_MINUTES, strict=True)

    def intent(self) -> FocusIntent:
        return FocusIntent(
            self.title,
            self.plan_item_id,
            self.local_date,
            self.started_at,
            self.ended_at,
            self.focused_seconds,
            self.planned_minutes,
        )


class FocusRoundSchema(ClosedSchema):
    id: UUID
    title: str | None
    plan_item_id: UUID | None
    local_date: date
    started_at: datetime
    ended_at: datetime
    focused_seconds: int
    planned_minutes: int


class FocusDaySchema(ClosedSchema):
    local_date: date
    focused_seconds: int = Field(ge=0)
    round_count: int = Field(ge=0)


class FocusResponse(ClosedSchema):
    contract_version: Literal["1.0"] = "1.0"
    local_date: date
    days: list[FocusDaySchema] = Field(min_length=HISTORY_DAYS, max_length=HISTORY_DAYS)
    rounds: list[FocusRoundSchema] = Field(max_length=MAX_LISTED)
    recent_titles: list[str] = Field(max_length=RECENT_TITLES)

    @classmethod
    def build(cls, view: FocusView) -> "FocusResponse":
        return cls(
            local_date=view.today,
            days=[
                FocusDaySchema(
                    local_date=day.local_date,
                    focused_seconds=day.focused_seconds,
                    round_count=day.round_count,
                )
                for day in view.days
            ],
            rounds=[
                FocusRoundSchema(
                    id=item.id,
                    title=item.intent.title,
                    plan_item_id=item.intent.plan_item_id,
                    local_date=item.intent.local_date,
                    started_at=item.intent.started_at,
                    ended_at=item.intent.ended_at,
                    focused_seconds=item.intent.focused_seconds,
                    planned_minutes=item.intent.planned_minutes,
                )
                for item in view.rounds
            ],
            recent_titles=list(view.recent_titles),
        )
