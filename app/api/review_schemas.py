"""Closed HTTP contracts for Review v1."""

from dataclasses import asdict
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from app.api.planning_schemas import ClosedSchema, PlanItemResponse
from app.domain.planning import PlanItem
from app.domain.review import (
    CODE,
    DAY_NOTE_LIMIT,
    KEY_LIMIT,
    MAX_BUSY,
    MAX_TASKS,
    NOTE_LIMIT,
    REASON_LIMIT,
    TITLE_LIMIT,
    WEEK_DAYS,
    Change,
    ChangeKind,
    Reason,
    Review,
    ReviewWeek,
)
from app.domain.water import GLASS_COUNT

Timezone = Annotated[str, Field(min_length=1, max_length=128, strict=True)]
Title = Annotated[str, Field(max_length=TITLE_LIMIT, strict=True)]
Code = Annotated[str, Field(pattern=f"^{CODE.pattern}$", strict=True)]


class ReviewTimezoneQuery(ClosedSchema):
    timezone: Timezone


class ReviewChangeInput(ClosedSchema):
    kind: ChangeKind
    title: Title | None = Field(
        default=None, description="Required, except when nothing changes."
    )
    plan_item_id: UUID | None = Field(
        default=None,
        description="The task this change is about, after it got its new place.",
    )


class ReviewStarInput(ClosedSchema):
    key: str = Field(min_length=1, max_length=KEY_LIMIT, strict=True)
    title: str = Field(min_length=1, max_length=TITLE_LIMIT, strict=True)


class ReviewReasonInput(ClosedSchema):
    plan_item_id: UUID | None = None
    code: Reason | None = None
    text: Annotated[str, Field(max_length=REASON_LIMIT, strict=True)] | None = None


class ChangeReviewWeekRequest(ClosedSchema):
    """Only what is sent changes. Null takes an answer back."""

    timezone: Timezone
    proud: ReviewStarInput | None = None
    reason: ReviewReasonInput | None = None
    note: Annotated[str, Field(max_length=NOTE_LIMIT, strict=True)] | None = None
    observation: Code | None = Field(
        default=None, description="What the coach said this week, as a code."
    )
    change: ReviewChangeInput | None = None
    is_reviewed: StrictBool = False

    @model_validator(mode="after")
    def something_changes(self):
        if not self.model_fields_set - {"timezone"}:
            raise ValueError("A change is required")
        return self

    def changes(self) -> dict[str, object]:
        sent = self.model_fields_set
        found: dict[str, object] = {}
        if "proud" in sent:
            found["proud_key"] = self.proud.key if self.proud else None
            found["proud_title"] = self.proud.title if self.proud else None
        if "reason" in sent:
            reason = self.reason or ReviewReasonInput()
            found["reason_item_id"] = reason.plan_item_id
            found["reason"] = reason.code
            found["reason_text"] = reason.text
        if "change" in sent:
            found["change"] = self.change and Change(
                self.change.kind, self.change.title, self.change.plan_item_id
            )
        for name in ("note", "observation", "is_reviewed"):
            if name in sent:
                found[name] = getattr(self, name)
        return found


class ChangeReviewDayRequest(ClosedSchema):
    """Only what is sent changes. Null takes an answer back."""

    timezone: Timezone
    good_title: Title | None = None
    note: Annotated[str, Field(max_length=DAY_NOTE_LIMIT, strict=True)] | None = None

    @model_validator(mode="after")
    def something_changes(self):
        if not self.model_fields_set - {"timezone"}:
            raise ValueError("A change is required")
        return self


class LeaveOutRequest(ClosedSchema):
    timezone: Timezone
    week_start: date
    is_left_out: StrictBool


class ReviewTaskSchema(ClosedSchema):
    item: PlanItemResponse
    path: list[date] = Field(
        description="The days it was planned for during this week, in order, when it "
        "was put off. Empty when it was not. Moves before 2026-12-28 are unknown."
    )


class ReviewWaterDaySchema(ClosedSchema):
    local_date: date
    filled_count: int = Field(ge=1, le=GLASS_COUNT)


class ReviewWaterSchema(ClosedSchema):
    glass_count: int
    days: list[ReviewWaterDaySchema] = Field(
        max_length=WEEK_DAYS, description="Only days with a record. Others are unknown."
    )


class ReviewFocusDaySchema(ClosedSchema):
    local_date: date
    focused_seconds: int = Field(ge=1)
    round_count: int = Field(ge=1)


class ReviewFocusTopSchema(ClosedSchema):
    title: str
    focused_seconds: int


class ReviewFocusSchema(ClosedSchema):
    days: list[ReviewFocusDaySchema] = Field(max_length=WEEK_DAYS)
    top: ReviewFocusTopSchema | None


class ReviewBusySchema(ClosedSchema):
    start_at: datetime
    end_at: datetime | None


class ReviewComingDaySchema(ClosedSchema):
    local_date: date
    busy: list[ReviewBusySchema] = Field(max_length=MAX_BUSY)


class ReviewDaySchema(ClosedSchema):
    local_date: date
    good_title: str | None
    note: str | None


class ReviewStarSchema(ClosedSchema):
    key: str
    title: str


class ReviewReasonSchema(ClosedSchema):
    plan_item_id: UUID | None
    code: Reason | None
    text: str | None


class ReviewChangeSchema(ClosedSchema):
    kind: ChangeKind
    title: str | None
    plan_item_id: UUID | None


class ReviewSchema(ClosedSchema):
    proud: ReviewStarSchema | None
    reason: ReviewReasonSchema | None
    note: str | None
    observation: str | None
    change: ReviewChangeSchema | None
    reviewed_at: datetime | None


class ReviewBeforeSchema(ClosedSchema):
    review: ReviewSchema | None
    change_item: PlanItemResponse | None = Field(
        description="How the task of last week's change stands now."
    )


class ReviewWeekResponse(ClosedSchema):
    contract_version: Literal["1.0"] = "1.0"
    local_date: date
    week_start: date
    week_end: date
    has_earlier: bool
    task_count: int = Field(ge=0, description="All tasks of the week, listed or not.")
    tasks: list[ReviewTaskSchema] = Field(max_length=MAX_TASKS)
    water: ReviewWaterSchema | None = Field(description="Null: Water is switched off.")
    focus: ReviewFocusSchema | None = Field(description="Null: Focus is switched off.")
    coming_days: list[ReviewComingDaySchema] = Field(
        min_length=WEEK_DAYS, max_length=WEEK_DAYS
    )
    days: list[ReviewDaySchema] = Field(max_length=WEEK_DAYS)
    review: ReviewSchema | None
    before: ReviewBeforeSchema
    left_out: list[str]

    @classmethod
    def build(cls, week: ReviewWeek) -> "ReviewWeekResponse":
        return cls(
            local_date=week.today,
            week_start=week.week_start,
            week_end=week.week_end,
            has_earlier=week.has_earlier,
            task_count=week.task_count,
            tasks=[
                ReviewTaskSchema(item=_item(task.item), path=list(task.path))
                for task in week.tasks
            ],
            water=(
                None
                if week.water is None
                else ReviewWaterSchema(
                    glass_count=GLASS_COUNT,
                    days=[
                        ReviewWaterDaySchema(local_date=day, filled_count=count)
                        for day, count in week.water
                    ],
                )
            ),
            focus=(
                None
                if week.focus is None
                else ReviewFocusSchema(
                    days=[ReviewFocusDaySchema(**asdict(day)) for day in week.focus],
                    top=week.focus_top
                    and ReviewFocusTopSchema(**asdict(week.focus_top)),
                )
            ),
            coming_days=[
                ReviewComingDaySchema(
                    local_date=day.local_date,
                    busy=[ReviewBusySchema(**asdict(busy)) for busy in day.busy],
                )
                for day in week.coming
            ],
            days=[ReviewDaySchema(**asdict(day)) for day in week.days],
            review=_review(week.review),
            before=ReviewBeforeSchema(
                review=_review(week.before.review),
                change_item=week.before.change_item and _item(week.before.change_item),
            ),
            left_out=list(week.left_out),
        )


def _item(item: PlanItem) -> PlanItemResponse:
    return PlanItemResponse(
        id=item.id,
        **asdict(item.intent),
        completed_at=item.completed_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
        version=item.version,
    )


def _review(value: Review | None) -> ReviewSchema | None:
    if value is None:
        return None
    return ReviewSchema(
        proud=(
            ReviewStarSchema(key=value.proud_key, title=value.proud_title)
            if value.proud_key and value.proud_title
            else None
        ),
        reason=(
            ReviewReasonSchema(
                plan_item_id=value.reason_item_id,
                code=value.reason,
                text=value.reason_text,
            )
            if value.reason or value.reason_text
            else None
        ),
        note=value.note,
        observation=value.observation,
        change=value.change
        and ReviewChangeSchema(
            kind=value.change.kind,
            title=value.change.title,
            plan_item_id=value.change.plan_item_id,
        ),
        reviewed_at=value.reviewed_at,
    )
