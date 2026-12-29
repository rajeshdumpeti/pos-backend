"""Workout: what was prepared for one day. Two new tables, nothing else changes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016_workout_day_setup"
down_revision = "0015_account_deleted_email"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workout_day_setups",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("workout_plan_session_id", sa.UUID(), nullable=True),
        sa.Column("start_time", sa.Time(), nullable=True),
        sa.Column("set_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_workout_day_setups__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workout_plan_session_id"],
            ["workout_plan_sessions.id"],
            name=op.f(
                "fk_workout_day_setups__workout_plan_session_id__wor__a85e136f24"
            ),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_day_setups")),
        sa.UniqueConstraint(
            "user_account_id",
            "local_date",
            name=op.f("uq_workout_day_setups__user_account_id__local_date"),
        ),
    )
    op.create_index(
        op.f("ix_workout_day_setups__workout_plan_session_id"),
        "workout_day_setups",
        ["workout_plan_session_id"],
    )
    op.create_table(
        "workout_setup_exercises",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workout_day_setup_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("change_kind", sa.String(length=8), nullable=False),
        sa.Column("exercise_key", sa.String(length=64), nullable=False),
        sa.Column("exercise_name", sa.String(length=60), nullable=False),
        sa.Column("measure_kind", sa.String(length=16), nullable=False),
        sa.Column("area_code", sa.String(length=16), nullable=False),
        sa.Column("set_count", sa.SmallInteger(), nullable=False),
        sa.Column("target_amount", sa.SmallInteger(), nullable=False),
        sa.Column("set_amounts", postgresql.ARRAY(sa.SmallInteger()), nullable=True),
        sa.Column("load_grams", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "area_code IN ('chest','back','shoulders','legs','arms','core','cardio','other')",
            name=op.f("ck_workout_setup_exercises__supported_area"),
        ),
        sa.CheckConstraint(
            "change_kind IN ('added','changed','left_out')",
            name=op.f("ck_workout_setup_exercises__supported_change"),
        ),
        sa.CheckConstraint(
            "length(btrim(exercise_name)) > 0",
            name=op.f("ck_workout_setup_exercises__exercise_name_filled"),
        ),
        sa.CheckConstraint(
            "load_grams IS NULL OR (measure_kind = 'load_reps' AND load_grams BETWEEN 0 AND 500000)",
            name=op.f("ck_workout_setup_exercises__load_bounded"),
        ),
        sa.CheckConstraint(
            "measure_kind IN ('load_reps','reps','seconds','minutes')",
            name=op.f("ck_workout_setup_exercises__supported_measure"),
        ),
        sa.CheckConstraint(
            "position >= 0",
            name=op.f("ck_workout_setup_exercises__position_not_negative"),
        ),
        sa.CheckConstraint(
            "set_amounts IS NULL OR (cardinality(set_amounts) = set_count AND 1 <= ALL (set_amounts) AND 3600 >= ALL (set_amounts) AND array_position(set_amounts, NULL) IS NULL)",
            name=op.f("ck_workout_setup_exercises__set_amounts_bounded"),
        ),
        sa.CheckConstraint(
            "set_count BETWEEN 1 AND 10",
            name=op.f("ck_workout_setup_exercises__set_count_bounded"),
        ),
        sa.CheckConstraint(
            "target_amount BETWEEN 1 AND 3600",
            name=op.f("ck_workout_setup_exercises__target_amount_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["workout_day_setup_id"],
            ["workout_day_setups.id"],
            name=op.f(
                "fk_workout_setup_exercises__workout_day_setup_id__w__a80784c0bd"
            ),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_setup_exercises")),
        sa.UniqueConstraint(
            "workout_day_setup_id",
            "exercise_key",
            name=op.f("uq_workout_setup_exercises__workout_day_setup_id__exercise_key"),
        ),
    )


def downgrade() -> None:
    op.drop_table("workout_setup_exercises")
    op.drop_index(
        op.f("ix_workout_day_setups__workout_plan_session_id"),
        table_name="workout_day_setups",
    )
    op.drop_table("workout_day_setups")
