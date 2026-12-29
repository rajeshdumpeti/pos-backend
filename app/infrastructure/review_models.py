"""Review persistence: the person's answers. Facts stay with the parts they come from."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.relational import RelationalBase


def _key() -> Mapped[UUID]:
    return mapped_column(PG_UUID(as_uuid=True), primary_key=True)


def _account() -> Mapped[UUID]:
    return mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )


def _item() -> Mapped[UUID | None]:
    # An answer outlives its task.
    return mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("plan_items.id", ondelete="SET NULL"),
        nullable=True,
    )


def _text(limit: int) -> Mapped[str | None]:
    return mapped_column(String(limit), nullable=True)


def _instant(nullable: bool = False) -> Mapped[datetime]:
    return mapped_column(TIMESTAMP(timezone=True), nullable=nullable)


class ReviewWeekModel(RelationalBase):
    """The answers for one week. Words in here are personal: never log them."""

    __tablename__ = "review_weeks"
    __table_args__ = (
        UniqueConstraint("user_account_id", "week_start"),
        CheckConstraint(
            "extract(isodow from week_start) = 1", info={"purpose": "starts_on_monday"}
        ),
        CheckConstraint(
            "(proud_key IS NULL) = (proud_title IS NULL)",
            info={"purpose": "whole_star"},
        ),
        CheckConstraint(
            "reason_code IS NULL OR reason_code IN ('no_time','how_to_start','no_energy','came_up','not_important')",
            info={"purpose": "supported_reason"},
        ),
        CheckConstraint(
            "change_kind IS NULL OR change_kind IN ('plan','let_go','none')",
            info={"purpose": "supported_change"},
        ),
        CheckConstraint(
            "(change_kind IS NOT NULL AND change_kind IN ('plan','let_go')) = (change_title IS NOT NULL)",
            info={"purpose": "whole_change"},
        ),
        CheckConstraint("updated_at >= created_at", info={"purpose": "audit_order"}),
        Index(None, "reason_item_id"),
        Index(None, "change_item_id"),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    proud_key: Mapped[str | None] = _text(80)
    proud_title: Mapped[str | None] = _text(200)
    reason_item_id: Mapped[UUID | None] = _item()
    reason_code: Mapped[str | None] = _text(16)
    reason_text: Mapped[str | None] = _text(160)
    note: Mapped[str | None] = _text(400)
    observation_code: Mapped[str | None] = _text(32)
    change_kind: Mapped[str | None] = _text(8)
    change_title: Mapped[str | None] = _text(200)
    change_item_id: Mapped[UUID | None] = _item()
    change_item_moved_at: Mapped[datetime | None] = _instant(True)
    reviewed_at: Mapped[datetime | None] = _instant(True)
    created_at: Mapped[datetime] = _instant()
    updated_at: Mapped[datetime] = _instant()


class ReviewDayModel(RelationalBase):
    """The evening question. Personal: never log it."""

    __tablename__ = "review_days"
    __table_args__ = (
        UniqueConstraint("user_account_id", "local_date"),
        CheckConstraint("updated_at >= created_at", info={"purpose": "audit_order"}),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    good_title: Mapped[str | None] = _text(200)
    note: Mapped[str | None] = _text(300)
    created_at: Mapped[datetime] = _instant()
    updated_at: Mapped[datetime] = _instant()


class ReviewLeftOutModel(RelationalBase):
    """An observation the person called wrong."""

    __tablename__ = "review_left_out"
    __table_args__ = (UniqueConstraint("user_account_id", "observation_code"),)
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    observation_code: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = _instant()
