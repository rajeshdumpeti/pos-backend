"""Water persistence: one row for a day with at least one full glass."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, Date, ForeignKey, SmallInteger, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.relational import RelationalBase


class WaterDayModel(RelationalBase):
    __tablename__ = "water_days"
    __table_args__ = (
        UniqueConstraint("user_account_id", "local_date"),
        CheckConstraint(
            "glass_mask BETWEEN 1 AND 255", info={"purpose": "glass_mask_bounded"}
        ),
        CheckConstraint("updated_at >= created_at", info={"purpose": "audit_order"}),
    )
    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    user_account_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Bit 0 is glass 1, bit 7 is glass 8.
    glass_mask: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
