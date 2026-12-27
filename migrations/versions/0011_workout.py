"""Workout: new tables only. Nothing existing changes, so the downgrade removes them."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0011_workout"
down_revision = "0010_water"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workout_next_targets",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("exercise_key", sa.String(length=64), nullable=False),
        sa.Column("target_amount", sa.SmallInteger(), nullable=False),
        sa.Column("load_grams", sa.Integer(), nullable=True),
        sa.Column("set_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "load_grams IS NULL OR load_grams BETWEEN 0 AND 500000",
            name=op.f("ck_workout_next_targets__load_bounded"),
        ),
        sa.CheckConstraint(
            "target_amount BETWEEN 1 AND 3600",
            name=op.f("ck_workout_next_targets__target_amount_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_workout_next_targets__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_next_targets")),
        sa.UniqueConstraint(
            "user_account_id",
            "exercise_key",
            name=op.f("uq_workout_next_targets__user_account_id__exercise_key"),
        ),
    )
    op.create_table(
        "workout_plans",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("source_kind", sa.String(length=8), nullable=False),
        sa.Column("goal_code", sa.String(length=16), nullable=True),
        sa.Column("experience_code", sa.String(length=8), nullable=True),
        sa.Column("weight_unit", sa.String(length=2), nullable=False),
        sa.Column("rotation_from", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "experience_code IS NULL OR experience_code IN ('new','some','regular')",
            name=op.f("ck_workout_plans__supported_experience"),
        ),
        sa.CheckConstraint(
            "goal_code IS NULL OR goal_code IN ('build_muscle','get_stronger','lose_weight','stay_healthy')",
            name=op.f("ck_workout_plans__supported_goal"),
        ),
        sa.CheckConstraint(
            "source_kind IN ('coach','own')",
            name=op.f("ck_workout_plans__supported_source"),
        ),
        sa.CheckConstraint(
            "weight_unit IN ('kg','lb')",
            name=op.f("ck_workout_plans__supported_weight_unit"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at AND version > 0",
            name=op.f("ck_workout_plans__audit_order"),
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_workout_plans__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_plans")),
        sa.UniqueConstraint(
            "user_account_id", name=op.f("uq_workout_plans__user_account_id")
        ),
    )
    op.create_table(
        "workout_rest_notes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("feeling_code", sa.String(length=16), nullable=True),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.CheckConstraint(
            "feeling_code IS NULL OR feeling_code IN ('fresh','a_bit_sore','very_sore')",
            name=op.f("ck_workout_rest_notes__supported_feeling"),
        ),
        sa.CheckConstraint(
            "feeling_code IS NOT NULL OR note IS NOT NULL",
            name=op.f("ck_workout_rest_notes__not_empty"),
        ),
        sa.CheckConstraint(
            "note IS NULL OR length(note) BETWEEN 1 AND 300",
            name=op.f("ck_workout_rest_notes__note_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_workout_rest_notes__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_rest_notes")),
        sa.UniqueConstraint(
            "user_account_id",
            "local_date",
            name=op.f("uq_workout_rest_notes__user_account_id__local_date"),
        ),
    )
    op.create_table(
        "workout_plan_schedules",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workout_plan_id", sa.UUID(), nullable=False),
        sa.Column("from_date", sa.Date(), nullable=False),
        sa.Column("weekday_mask", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(
            "weekday_mask BETWEEN 1 AND 127",
            name=op.f("ck_workout_plan_schedules__weekday_mask_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["workout_plan_id"],
            ["workout_plans.id"],
            name=op.f("fk_workout_plan_schedules__workout_plan_id__workout_plans"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_plan_schedules")),
        sa.UniqueConstraint(
            "workout_plan_id",
            "from_date",
            name=op.f("uq_workout_plan_schedules__workout_plan_id__from_date"),
        ),
    )
    op.create_table(
        "workout_plan_sessions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workout_plan_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.CheckConstraint(
            "length(btrim(name)) > 0",
            name=op.f("ck_workout_plan_sessions__name_filled"),
        ),
        sa.CheckConstraint(
            "position >= 0",
            name=op.f("ck_workout_plan_sessions__position_not_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["workout_plan_id"],
            ["workout_plans.id"],
            name=op.f("fk_workout_plan_sessions__workout_plan_id__workout_plans"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_plan_sessions")),
    )
    op.create_index(
        op.f("ix_workout_plan_sessions__workout_plan_id__position"),
        "workout_plan_sessions",
        ["workout_plan_id", "position"],
        unique=False,
    )
    op.create_table(
        "workout_day_choices",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("choice_kind", sa.String(length=8), nullable=False),
        sa.Column("workout_plan_session_id", sa.UUID(), nullable=True),
        sa.Column("plan_session_position", sa.SmallInteger(), nullable=True),
        sa.Column("decided_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "choice_kind IN ('added','moved','skipped')",
            name=op.f("ck_workout_day_choices__supported_choice"),
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_workout_day_choices__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workout_plan_session_id"],
            ["workout_plan_sessions.id"],
            name=op.f(
                "fk_workout_day_choices__workout_plan_session_id__wo__27f510487b"
            ),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_day_choices")),
        sa.UniqueConstraint(
            "user_account_id",
            "local_date",
            name=op.f("uq_workout_day_choices__user_account_id__local_date"),
        ),
    )
    op.create_index(
        op.f("ix_workout_day_choices__workout_plan_session_id"),
        "workout_day_choices",
        ["workout_plan_session_id"],
        unique=False,
    )
    op.create_table(
        "workout_plan_exercises",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workout_plan_session_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("exercise_key", sa.String(length=64), nullable=False),
        sa.Column("exercise_name", sa.String(length=60), nullable=False),
        sa.Column("measure_kind", sa.String(length=16), nullable=False),
        sa.Column("area_code", sa.String(length=16), nullable=False),
        sa.Column("set_count", sa.SmallInteger(), nullable=False),
        sa.Column("target_amount", sa.SmallInteger(), nullable=False),
        sa.Column("start_load_grams", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "area_code IN ('chest','back','shoulders','legs','arms','core','cardio','other')",
            name=op.f("ck_workout_plan_exercises__supported_area"),
        ),
        sa.CheckConstraint(
            "measure_kind IN ('load_reps','reps','seconds','minutes')",
            name=op.f("ck_workout_plan_exercises__supported_measure"),
        ),
        sa.CheckConstraint(
            "start_load_grams IS NULL OR (measure_kind = 'load_reps' AND start_load_grams BETWEEN 0 AND 500000)",
            name=op.f("ck_workout_plan_exercises__start_load_bounded"),
        ),
        sa.CheckConstraint(
            "length(btrim(exercise_name)) > 0",
            name=op.f("ck_workout_plan_exercises__exercise_name_filled"),
        ),
        sa.CheckConstraint(
            "position >= 0",
            name=op.f("ck_workout_plan_exercises__position_not_negative"),
        ),
        sa.CheckConstraint(
            "set_count BETWEEN 1 AND 10",
            name=op.f("ck_workout_plan_exercises__set_count_bounded"),
        ),
        sa.CheckConstraint(
            "target_amount BETWEEN 1 AND 3600",
            name=op.f("ck_workout_plan_exercises__target_amount_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["workout_plan_session_id"],
            ["workout_plan_sessions.id"],
            name=op.f("fk_workout_plan_exercises__workout_plan_session_id__a95c349773"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_plan_exercises")),
        sa.UniqueConstraint(
            "workout_plan_session_id",
            "exercise_key",
            name=op.f("uq_workout_plan_exercises__workout_plan_session_id__63d0dbabbc"),
        ),
    )
    op.create_table(
        "workouts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("workout_plan_session_id", sa.UUID(), nullable=True),
        sa.Column("plan_session_position", sa.SmallInteger(), nullable=True),
        sa.Column("takes_plan_turn", sa.Boolean(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("started_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("finished_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "finished_at >= started_at",
            name=op.f("ck_workouts__finished_after_started"),
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0", name=op.f("ck_workouts__name_filled")
        ),
        sa.CheckConstraint(
            "note IS NULL OR length(note) BETWEEN 1 AND 300",
            name=op.f("ck_workouts__note_bounded"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at AND version > 0",
            name=op.f("ck_workouts__audit_order"),
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_workouts__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workout_plan_session_id"],
            ["workout_plan_sessions.id"],
            name=op.f("fk_workouts__workout_plan_session_id__workout_plan_sessions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workouts")),
    )
    op.create_index(
        "ix_workouts__user_account_id__finished_at",
        "workouts",
        [
            "user_account_id",
            sa.literal_column("finished_at DESC"),
            sa.literal_column("id DESC"),
        ],
        unique=False,
    )
    op.create_index(
        op.f("ix_workouts__user_account_id__local_date"),
        "workouts",
        ["user_account_id", "local_date"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workouts__workout_plan_session_id"),
        "workouts",
        ["workout_plan_session_id"],
        unique=False,
    )
    op.create_table(
        "workout_entries",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workout_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("exercise_key", sa.String(length=64), nullable=False),
        sa.Column("exercise_name", sa.String(length=60), nullable=False),
        sa.Column("measure_kind", sa.String(length=16), nullable=False),
        sa.Column("area_code", sa.String(length=16), nullable=False),
        sa.Column("replaces_exercise_key", sa.String(length=64), nullable=True),
        sa.Column("replaces_exercise_name", sa.String(length=60), nullable=True),
        sa.Column("is_skipped", sa.Boolean(), nullable=False),
        sa.Column("planned_set_count", sa.SmallInteger(), nullable=False),
        sa.Column("target_amount", sa.SmallInteger(), nullable=False),
        sa.Column("target_load_grams", sa.Integer(), nullable=True),
        sa.Column("goal_amount", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(
            "area_code IN ('chest','back','shoulders','legs','arms','core','cardio','other')",
            name=op.f("ck_workout_entries__supported_area"),
        ),
        sa.CheckConstraint(
            "measure_kind IN ('load_reps','reps','seconds','minutes')",
            name=op.f("ck_workout_entries__supported_measure"),
        ),
        sa.CheckConstraint(
            "target_load_grams IS NULL OR (measure_kind = 'load_reps' AND target_load_grams BETWEEN 0 AND 500000)",
            name=op.f("ck_workout_entries__target_load_bounded"),
        ),
        sa.CheckConstraint(
            "(replaces_exercise_key IS NULL) = (replaces_exercise_name IS NULL)",
            name=op.f("ck_workout_entries__whole_substitution"),
        ),
        sa.CheckConstraint(
            "length(btrim(exercise_name)) > 0",
            name=op.f("ck_workout_entries__exercise_name_filled"),
        ),
        sa.CheckConstraint(
            "planned_set_count BETWEEN 0 AND 20",
            name=op.f("ck_workout_entries__planned_set_count_bounded"),
        ),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_workout_entries__position_not_negative")
        ),
        sa.CheckConstraint(
            "target_amount BETWEEN 1 AND 3600 AND goal_amount BETWEEN 1 AND 3600",
            name=op.f("ck_workout_entries__targets_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["workout_id"],
            ["workouts.id"],
            name=op.f("fk_workout_entries__workout_id__workouts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_entries")),
        sa.UniqueConstraint(
            "workout_id",
            "position",
            name=op.f("uq_workout_entries__workout_id__position"),
        ),
    )
    op.create_table(
        "workout_sets",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workout_entry_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("amount", sa.SmallInteger(), nullable=True),
        sa.Column("load_grams", sa.Integer(), nullable=True),
        sa.Column("distance_meters", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "amount IS NULL OR amount BETWEEN 1 AND 3600",
            name=op.f("ck_workout_sets__amount_bounded"),
        ),
        sa.CheckConstraint(
            "distance_meters IS NULL OR (amount IS NOT NULL AND distance_meters BETWEEN 1 AND 300000)",
            name=op.f("ck_workout_sets__distance_bounded"),
        ),
        sa.CheckConstraint(
            "load_grams IS NULL OR (amount IS NOT NULL AND load_grams BETWEEN 0 AND 500000)",
            name=op.f("ck_workout_sets__load_bounded"),
        ),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_workout_sets__position_not_negative")
        ),
        sa.ForeignKeyConstraint(
            ["workout_entry_id"],
            ["workout_entries.id"],
            name=op.f("fk_workout_sets__workout_entry_id__workout_entries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_sets")),
        sa.UniqueConstraint(
            "workout_entry_id",
            "position",
            name=op.f("uq_workout_sets__workout_entry_id__position"),
        ),
    )


def downgrade() -> None:
    op.drop_table("workout_sets")
    op.drop_table("workout_entries")
    op.drop_index(op.f("ix_workouts__workout_plan_session_id"), table_name="workouts")
    op.drop_index(
        op.f("ix_workouts__user_account_id__local_date"), table_name="workouts"
    )
    op.drop_index("ix_workouts__user_account_id__finished_at", table_name="workouts")
    op.drop_table("workouts")
    op.drop_table("workout_plan_exercises")
    op.drop_index(
        op.f("ix_workout_day_choices__workout_plan_session_id"),
        table_name="workout_day_choices",
    )
    op.drop_table("workout_day_choices")
    op.drop_index(
        op.f("ix_workout_plan_sessions__workout_plan_id__position"),
        table_name="workout_plan_sessions",
    )
    op.drop_table("workout_plan_sessions")
    op.drop_table("workout_plan_schedules")
    op.drop_table("workout_rest_notes")
    op.drop_table("workout_plans")
    op.drop_table("workout_next_targets")
