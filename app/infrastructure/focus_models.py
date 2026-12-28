"""Focus persistence: one row for each finished round."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
)
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.relational import RelationalBase


class FocusRoundModel(RelationalBase):
    __tablename__ = "focus_rounds"
    __table_args__ = (
        CheckConstraint(
            "title IS NULL OR length(title) BETWEEN 1 AND 200",
            info={"purpose": "title_bounded"},
        ),
        CheckConstraint(
            "focused_seconds BETWEEN 60 AND 14400",
            info={"purpose": "focused_seconds_bounded"},
        ),
        CheckConstraint(
            "planned_minutes BETWEEN 1 AND 240",
            info={"purpose": "planned_minutes_bounded"},
        ),
        CheckConstraint("ended_at >= started_at", info={"purpose": "time_order"}),
        CheckConstraint("updated_at >= created_at", info={"purpose": "audit_order"}),
        Index(None, "user_account_id", "local_date", "ended_at"),
        Index(None, "plan_item_id"),
    )
    # The phone chooses it, so a round sent twice is stored once.
    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    user_account_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The time stays when the task is deleted.
    plan_item_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("plan_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    focused_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    planned_minutes: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
