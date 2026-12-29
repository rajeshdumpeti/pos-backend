"""Closed HTTP contracts for Water v1. Glasses are numbered 1 to 8."""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StrictBool

from app.api.planning_schemas import ClosedSchema
from app.domain.water import GLASS_COUNT, HISTORY_DAYS, WaterView

Timezone = Annotated[str, Field(min_length=1, max_length=128, strict=True)]
GlassNumber = Annotated[int, Field(ge=1, le=GLASS_COUNT, strict=True)]


class WaterTimezoneQuery(ClosedSchema):
    timezone: Timezone


class SetWaterDayRequest(ClosedSchema):
    timezone: Timezone
    filled_glasses: list[GlassNumber] = Field(max_length=GLASS_COUNT)
    is_correction: StrictBool = Field(
        default=False,
        description="The person corrects a past day on purpose, up to 31 days back.",
    )


class WaterDaySchema(ClosedSchema):
    local_date: date
    filled_count: int = Field(ge=0, le=GLASS_COUNT)


class WaterResponse(ClosedSchema):
    contract_version: Literal["1.0"] = "1.0"
    local_date: date
    glass_count: int
    filled_glasses: list[int]
    days: list[WaterDaySchema] = Field(min_length=HISTORY_DAYS, max_length=HISTORY_DAYS)
    has_history: bool

    @classmethod
    def build(cls, view: WaterView) -> "WaterResponse":
        return cls(
            local_date=view.today,
            glass_count=GLASS_COUNT,
            filled_glasses=list(view.glasses),
            days=[
                WaterDaySchema(local_date=day, filled_count=count)
                for day, count in view.days
            ],
            has_history=view.has_history,
        )
