"""Programs persistence. Owned by an account; deleting a program removes everything in it."""

from datetime import date, datetime, time
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.relational import RelationalBase


class ProgramModel(RelationalBase):
    __tablename__ = "programs"
    __table_args__ = (
        UniqueConstraint("user_account_id", "creation_key_digest"),
        CheckConstraint(
            "length(btrim(name)) > 0 AND length(name) <= 60",
            info={"purpose": "name_bounded"},
        ),
        CheckConstraint(
            "template_code IN ('fitness_reset','better_sleep','reading_habit','blank')",
            info={"purpose": "supported_template"},
        ),
        CheckConstraint(
            "length_weeks BETWEEN 1 AND 26", info={"purpose": "length_bounded"}
        ),
        CheckConstraint(
            "ended_on IS NULL OR is_closed", info={"purpose": "ended_is_closed"}
        ),
        CheckConstraint(
            "updated_at >= created_at AND version > 0", info={"purpose": "audit_order"}
        ),
        # The rule "one open program at a time", enforced by the database.
        Index(
            "uq_programs__one_open_per_account",
            "user_account_id",
            unique=True,
            postgresql_where=text("NOT is_closed"),
        ),
        Index(None, "user_account_id", "start_date"),
    )
    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    user_account_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    template_code: Mapped[str] = mapped_column(String(32), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    length_weeks: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    check_in_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    ended_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_closed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    creation_key_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    creation_request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)


class ProgramHabitModel(RelationalBase):
    __tablename__ = "program_habits"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(name)) > 0 AND length(name) <= 40",
            info={"purpose": "name_bounded"},
        ),
        CheckConstraint(
            "habit_kind IN ('sleep','workout','food','walk','read','calm','phone','water','other')",
            info={"purpose": "supported_kind"},
        ),
        CheckConstraint(
            "(target_kind = 'amount' AND target_unit IN ('min','hours','pages','g','glasses','steps','times')) OR (target_kind IN ('time','none') AND target_unit IS NULL)",
            info={"purpose": "target_shape"},
        ),
        CheckConstraint("points BETWEEN 1 AND 10", info={"purpose": "points_bounded"}),
        CheckConstraint(
            "weekday_mask BETWEEN 1 AND 127", info={"purpose": "weekday_mask_bounded"}
        ),
        CheckConstraint("position >= 0", info={"purpose": "position_not_negative"}),
        Index(None, "program_id", "position"),
    )
    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    program_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("programs.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    habit_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    target_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    target_unit: Mapped[str | None] = mapped_column(String(8), nullable=True)
    points: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Bit 0 is Monday, bit 6 is Sunday. A day that is off is a rest day.
    weekday_mask: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    reminder_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    is_removed: Mapped[bool] = mapped_column(Boolean, nullable=False)


class ProgramHabitTargetModel(RelationalBase):
    __tablename__ = "program_habit_targets"
    __table_args__ = (
        UniqueConstraint("program_habit_id", "from_week"),
        CheckConstraint(
            "from_week BETWEEN 1 AND 26", info={"purpose": "from_week_bounded"}
        ),
        CheckConstraint(
            "(target_amount IS NOT NULL AND target_amount BETWEEN 1 AND 100000 AND target_time IS NULL) OR (target_amount IS NULL AND target_time IS NOT NULL)",
            info={"purpose": "one_target"},
        ),
    )
    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    program_habit_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("program_habits.id", ondelete="CASCADE"),
        nullable=False,
    )
    from_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    target_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_time: Mapped[time | None] = mapped_column(Time, nullable=True)


class ProgramPauseModel(RelationalBase):
    __tablename__ = "program_pauses"
    __table_args__ = (
        CheckConstraint(
            "end_date IS NULL OR end_date >= start_date",
            info={"purpose": "date_order"},
        ),
        Index(None, "program_id"),
    )
    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    program_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("programs.id", ondelete="CASCADE"),
        nullable=False,
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class ProgramDayModel(RelationalBase):
    """One recorded day. The food note and mood are personal: never log them."""

    __tablename__ = "program_days"
    __table_args__ = (
        UniqueConstraint("program_id", "local_date"),
        CheckConstraint(
            "food_note IS NULL OR length(food_note) BETWEEN 1 AND 500",
            info={"purpose": "food_note_bounded"},
        ),
        CheckConstraint(
            "mood IS NULL OR mood IN ('good','okay','low')",
            info={"purpose": "supported_mood"},
        ),
    )
    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    program_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("programs.id", ondelete="CASCADE"),
        nullable=False,
    )
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    food_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    mood: Mapped[str | None] = mapped_column(String(8), nullable=True)
    checked_in_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )


class ProgramDayEntryModel(RelationalBase):
    """A habit on a recorded day, with the points it was worth that day."""

    __tablename__ = "program_day_entries"
    __table_args__ = (
        UniqueConstraint("program_day_id", "program_habit_id"),
        CheckConstraint("points BETWEEN 1 AND 10", info={"purpose": "points_bounded"}),
        Index(None, "program_habit_id"),
    )
    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    program_day_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("program_days.id", ondelete="CASCADE"),
        nullable=False,
    )
    program_habit_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("program_habits.id", ondelete="CASCADE"),
        nullable=False,
    )
    points: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_rest_day: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_done: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
