"""Workout persistence. Owned by an account and removed with it."""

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
from sqlalchemy.dialects.postgresql import ARRAY, TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.relational import RelationalBase

_MEASURES = "'load_reps','reps','seconds','minutes','steps'"
_AREAS = "'chest','back','shoulders','legs','arms','core','cardio','other'"


def _exercise_checks() -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint(
            "length(btrim(exercise_name)) > 0", info={"purpose": "exercise_name_filled"}
        ),
        CheckConstraint(
            f"measure_kind IN ({_MEASURES})", info={"purpose": "supported_measure"}
        ),
        CheckConstraint(f"area_code IN ({_AREAS})", info={"purpose": "supported_area"}),
        CheckConstraint("position >= 0", info={"purpose": "position_not_negative"}),
    )


def _key() -> Mapped[UUID]:
    return mapped_column(PG_UUID(as_uuid=True), primary_key=True)


def _account() -> Mapped[UUID]:
    return mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )


def _instant() -> Mapped[datetime]:
    return mapped_column(TIMESTAMP(timezone=True), nullable=False)


class WorkoutPlanModel(RelationalBase):
    __tablename__ = "workout_plans"
    __table_args__ = (
        # The rule "one plan per account", enforced by the database.
        UniqueConstraint("user_account_id"),
        CheckConstraint(
            "source_kind IN ('coach','own')", info={"purpose": "supported_source"}
        ),
        CheckConstraint(
            "goal_code IS NULL OR goal_code IN ('build_muscle','get_stronger','lose_weight','stay_healthy')",
            info={"purpose": "supported_goal"},
        ),
        CheckConstraint(
            "experience_code IS NULL OR experience_code IN ('new','some','regular')",
            info={"purpose": "supported_experience"},
        ),
        CheckConstraint(
            "weight_unit IN ('kg','lb')", info={"purpose": "supported_weight_unit"}
        ),
        CheckConstraint(
            "updated_at >= created_at AND version > 0", info={"purpose": "audit_order"}
        ),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    source_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    goal_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    experience_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    weight_unit: Mapped[str] = mapped_column(String(2), nullable=False)
    rotation_from: Mapped[datetime] = _instant()
    created_at: Mapped[datetime] = _instant()
    updated_at: Mapped[datetime] = _instant()
    version: Mapped[int] = mapped_column(Integer, nullable=False)


class WorkoutPlanScheduleModel(RelationalBase):
    """The training days from one date on, so a change never rewrites earlier weeks."""

    __tablename__ = "workout_plan_schedules"
    __table_args__ = (
        UniqueConstraint("workout_plan_id", "from_date"),
        CheckConstraint(
            "weekday_mask BETWEEN 1 AND 127", info={"purpose": "weekday_mask_bounded"}
        ),
    )
    id: Mapped[UUID] = _key()
    workout_plan_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workout_plans.id", ondelete="CASCADE"),
        nullable=False,
    )
    from_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Bit 0 is Monday, bit 6 is Sunday.
    weekday_mask: Mapped[int] = mapped_column(SmallInteger, nullable=False)


class WorkoutPlanSessionModel(RelationalBase):
    __tablename__ = "workout_plan_sessions"
    __table_args__ = (
        CheckConstraint("length(btrim(name)) > 0", info={"purpose": "name_filled"}),
        CheckConstraint("position >= 0", info={"purpose": "position_not_negative"}),
        Index(None, "workout_plan_id", "position"),
    )
    id: Mapped[UUID] = _key()
    workout_plan_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workout_plans.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    name: Mapped[str] = mapped_column(String(40), nullable=False)


class WorkoutPlanExerciseModel(RelationalBase):
    __tablename__ = "workout_plan_exercises"
    __table_args__ = (
        UniqueConstraint("workout_plan_session_id", "exercise_key"),
        *_exercise_checks(),
        CheckConstraint(
            "set_count BETWEEN 1 AND 10", info={"purpose": "set_count_bounded"}
        ),
        CheckConstraint(
            "target_amount BETWEEN 1 AND 30000",
            info={"purpose": "target_amount_bounded"},
        ),
        CheckConstraint(
            "start_load_grams IS NULL OR (measure_kind = 'load_reps' AND start_load_grams BETWEEN 0 AND 500000)",
            info={"purpose": "start_load_bounded"},
        ),
    )
    id: Mapped[UUID] = _key()
    workout_plan_session_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workout_plan_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    exercise_key: Mapped[str] = mapped_column(String(64), nullable=False)
    exercise_name: Mapped[str] = mapped_column(String(60), nullable=False)
    measure_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    area_code: Mapped[str] = mapped_column(String(16), nullable=False)
    set_count: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    target_amount: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    start_load_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)


class WorkoutModel(RelationalBase):
    """One finished workout. The note is personal: never log it."""

    __tablename__ = "workouts"
    __table_args__ = (
        CheckConstraint("length(btrim(name)) > 0", info={"purpose": "name_filled"}),
        CheckConstraint(
            "note IS NULL OR length(note) BETWEEN 1 AND 300",
            info={"purpose": "note_bounded"},
        ),
        CheckConstraint(
            "finished_at >= started_at", info={"purpose": "finished_after_started"}
        ),
        CheckConstraint(
            "updated_at >= created_at AND version > 0", info={"purpose": "audit_order"}
        ),
        Index(
            "ix_workouts__user_account_id__finished_at",
            "user_account_id",
            text("finished_at DESC"),
            text("id DESC"),
        ),
        Index(None, "user_account_id", "local_date"),
        Index(None, "workout_plan_session_id"),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    # History outlives the plan it came from.
    workout_plan_session_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workout_plan_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    plan_session_position: Mapped[int | None] = mapped_column(
        SmallInteger, nullable=True
    )
    takes_plan_turn: Mapped[bool] = mapped_column(Boolean, nullable=False)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    started_at: Mapped[datetime] = _instant()
    finished_at: Mapped[datetime] = _instant()
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = _instant()
    updated_at: Mapped[datetime] = _instant()
    version: Mapped[int] = mapped_column(Integer, nullable=False)


class WorkoutEntryModel(RelationalBase):
    __tablename__ = "workout_entries"
    __table_args__ = (
        UniqueConstraint("workout_id", "position"),
        *_exercise_checks(),
        CheckConstraint(
            "planned_set_count BETWEEN 0 AND 20",
            info={"purpose": "planned_set_count_bounded"},
        ),
        CheckConstraint(
            "target_amount BETWEEN 1 AND 30000 AND goal_amount BETWEEN 1 AND 30000",
            info={"purpose": "targets_bounded"},
        ),
        CheckConstraint(
            "target_load_grams IS NULL OR (measure_kind = 'load_reps' AND target_load_grams BETWEEN 0 AND 500000)",
            info={"purpose": "target_load_bounded"},
        ),
        CheckConstraint(
            "(replaces_exercise_key IS NULL) = (replaces_exercise_name IS NULL)",
            info={"purpose": "whole_substitution"},
        ),
    )
    id: Mapped[UUID] = _key()
    workout_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workouts.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    exercise_key: Mapped[str] = mapped_column(String(64), nullable=False)
    exercise_name: Mapped[str] = mapped_column(String(60), nullable=False)
    measure_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    area_code: Mapped[str] = mapped_column(String(16), nullable=False)
    replaces_exercise_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    replaces_exercise_name: Mapped[str | None] = mapped_column(
        String(60), nullable=True
    )
    is_skipped: Mapped[bool] = mapped_column(Boolean, nullable=False)
    planned_set_count: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    target_amount: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    target_load_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    goal_amount: Mapped[int] = mapped_column(SmallInteger, nullable=False)


class WorkoutSetModel(RelationalBase):
    """An empty amount means the set was not done. It is never stored as zero."""

    __tablename__ = "workout_sets"
    __table_args__ = (
        UniqueConstraint("workout_entry_id", "position"),
        CheckConstraint("position >= 0", info={"purpose": "position_not_negative"}),
        CheckConstraint(
            "amount IS NULL OR amount BETWEEN 1 AND 30000",
            info={"purpose": "amount_bounded"},
        ),
        CheckConstraint(
            "load_grams IS NULL OR (amount IS NOT NULL AND load_grams BETWEEN 0 AND 500000)",
            info={"purpose": "load_bounded"},
        ),
        CheckConstraint(
            "distance_meters IS NULL OR (amount IS NOT NULL AND distance_meters BETWEEN 1 AND 300000)",
            info={"purpose": "distance_bounded"},
        ),
    )
    id: Mapped[UUID] = _key()
    workout_entry_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workout_entries.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    amount: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    load_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    distance_meters: Mapped[int | None] = mapped_column(Integer, nullable=True)


class WorkoutDayChoiceModel(RelationalBase):
    __tablename__ = "workout_day_choices"
    __table_args__ = (
        UniqueConstraint("user_account_id", "local_date"),
        CheckConstraint(
            "choice_kind IN ('added','moved','skipped')",
            info={"purpose": "supported_choice"},
        ),
        Index(None, "workout_plan_session_id"),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    choice_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    workout_plan_session_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workout_plan_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    plan_session_position: Mapped[int | None] = mapped_column(
        SmallInteger, nullable=True
    )
    decided_at: Mapped[datetime] = _instant()


class WorkoutRestNoteModel(RelationalBase):
    """How the body feels on a day without training. Personal: never log it."""

    __tablename__ = "workout_rest_notes"
    __table_args__ = (
        UniqueConstraint("user_account_id", "local_date"),
        CheckConstraint(
            "feeling_code IS NULL OR feeling_code IN ('fresh','a_bit_sore','very_sore')",
            info={"purpose": "supported_feeling"},
        ),
        CheckConstraint(
            "note IS NULL OR length(note) BETWEEN 1 AND 300",
            info={"purpose": "note_bounded"},
        ),
        CheckConstraint(
            "feeling_code IS NOT NULL OR note IS NOT NULL",
            info={"purpose": "not_empty"},
        ),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    feeling_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)


class WorkoutDaySetupModel(RelationalBase):
    """What was prepared for one day: when, which session, and other exercises."""

    __tablename__ = "workout_day_setups"
    __table_args__ = (
        UniqueConstraint("user_account_id", "local_date"),
        Index(None, "workout_plan_session_id"),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    workout_plan_session_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workout_plan_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    start_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    set_at: Mapped[datetime] = _instant()


class WorkoutSetupExerciseModel(RelationalBase):
    __tablename__ = "workout_setup_exercises"
    __table_args__ = (
        UniqueConstraint("workout_day_setup_id", "exercise_key"),
        *_exercise_checks(),
        CheckConstraint(
            "change_kind IN ('added','changed','left_out')",
            info={"purpose": "supported_change"},
        ),
        CheckConstraint(
            "set_count BETWEEN 1 AND 10", info={"purpose": "set_count_bounded"}
        ),
        CheckConstraint(
            "target_amount BETWEEN 1 AND 30000",
            info={"purpose": "target_amount_bounded"},
        ),
        CheckConstraint(
            "load_grams IS NULL OR (measure_kind = 'load_reps' AND load_grams BETWEEN 0 AND 500000)",
            info={"purpose": "load_bounded"},
        ),
        CheckConstraint(
            "set_amounts IS NULL OR (cardinality(set_amounts) = set_count AND 1 <= ALL (set_amounts) AND 30000 >= ALL (set_amounts) AND array_position(set_amounts, NULL) IS NULL)",
            info={"purpose": "set_amounts_bounded"},
        ),
    )
    id: Mapped[UUID] = _key()
    workout_day_setup_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workout_day_setups.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    change_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    exercise_key: Mapped[str] = mapped_column(String(64), nullable=False)
    exercise_name: Mapped[str] = mapped_column(String(60), nullable=False)
    measure_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    area_code: Mapped[str] = mapped_column(String(16), nullable=False)
    set_count: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    target_amount: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # Only when the sets differ, for example 12, 10 and 8 reps.
    set_amounts: Mapped[list[int] | None] = mapped_column(
        ARRAY(SmallInteger), nullable=True
    )
    load_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)


class WorkoutNextTargetModel(RelationalBase):
    __tablename__ = "workout_next_targets"
    __table_args__ = (
        UniqueConstraint("user_account_id", "exercise_key"),
        CheckConstraint(
            "target_amount BETWEEN 1 AND 30000",
            info={"purpose": "target_amount_bounded"},
        ),
        CheckConstraint(
            "load_grams IS NULL OR load_grams BETWEEN 0 AND 500000",
            info={"purpose": "load_bounded"},
        ),
    )
    id: Mapped[UUID] = _key()
    user_account_id: Mapped[UUID] = _account()
    exercise_key: Mapped[str] = mapped_column(String(64), nullable=False)
    target_amount: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    load_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    set_at: Mapped[datetime] = _instant()
