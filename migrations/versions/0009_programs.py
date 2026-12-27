"""Programs: new tables only. Nothing existing changes, so the downgrade removes them."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0009_programs"
down_revision = "0008_notification_inbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "programs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("template_code", sa.String(length=32), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("length_weeks", sa.SmallInteger(), nullable=False),
        sa.Column("check_in_time", sa.Time(), nullable=True),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column("is_closed", sa.Boolean(), nullable=False),
        sa.Column("creation_key_digest", sa.String(length=64), nullable=False),
        sa.Column("creation_request_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "template_code IN ('fitness_reset','better_sleep','reading_habit','blank')",
            name=op.f("ck_programs__supported_template"),
        ),
        sa.CheckConstraint(
            "ended_on IS NULL OR is_closed", name=op.f("ck_programs__ended_is_closed")
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0 AND length(name) <= 60",
            name=op.f("ck_programs__name_bounded"),
        ),
        sa.CheckConstraint(
            "length_weeks BETWEEN 1 AND 26", name=op.f("ck_programs__length_bounded")
        ),
        sa.CheckConstraint(
            "updated_at >= created_at AND version > 0",
            name=op.f("ck_programs__audit_order"),
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_programs__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_programs")),
        sa.UniqueConstraint(
            "user_account_id",
            "creation_key_digest",
            name=op.f("uq_programs__user_account_id__creation_key_digest"),
        ),
    )
    op.create_index(
        op.f("ix_programs__user_account_id__start_date"),
        "programs",
        ["user_account_id", "start_date"],
        unique=False,
    )
    op.create_index(
        "uq_programs__one_open_per_account",
        "programs",
        ["user_account_id"],
        unique=True,
        postgresql_where=sa.text("NOT is_closed"),
    )
    op.create_table(
        "program_days",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("program_id", sa.UUID(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("food_note", sa.String(length=500), nullable=True),
        sa.Column("mood", sa.String(length=8), nullable=True),
        sa.Column("checked_in_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint(
            "mood IS NULL OR mood IN ('good','okay','low')",
            name=op.f("ck_program_days__supported_mood"),
        ),
        sa.CheckConstraint(
            "food_note IS NULL OR length(food_note) BETWEEN 1 AND 500",
            name=op.f("ck_program_days__food_note_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["program_id"],
            ["programs.id"],
            name=op.f("fk_program_days__program_id__programs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_program_days")),
        sa.UniqueConstraint(
            "program_id",
            "local_date",
            name=op.f("uq_program_days__program_id__local_date"),
        ),
    )
    op.create_table(
        "program_habits",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("program_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("habit_kind", sa.String(length=16), nullable=False),
        sa.Column("target_kind", sa.String(length=8), nullable=False),
        sa.Column("target_unit", sa.String(length=8), nullable=True),
        sa.Column("points", sa.SmallInteger(), nullable=False),
        sa.Column("weekday_mask", sa.SmallInteger(), nullable=False),
        sa.Column("reminder_time", sa.Time(), nullable=True),
        sa.Column("is_removed", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "(target_kind = 'amount' AND target_unit IN ('min','hours','pages','g','glasses','steps','times')) OR (target_kind IN ('time','none') AND target_unit IS NULL)",
            name=op.f("ck_program_habits__target_shape"),
        ),
        sa.CheckConstraint(
            "habit_kind IN ('sleep','workout','food','walk','read','calm','phone','water','other')",
            name=op.f("ck_program_habits__supported_kind"),
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0 AND length(name) <= 40",
            name=op.f("ck_program_habits__name_bounded"),
        ),
        sa.CheckConstraint(
            "points BETWEEN 1 AND 10", name=op.f("ck_program_habits__points_bounded")
        ),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_program_habits__position_not_negative")
        ),
        sa.CheckConstraint(
            "weekday_mask BETWEEN 1 AND 127",
            name=op.f("ck_program_habits__weekday_mask_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["program_id"],
            ["programs.id"],
            name=op.f("fk_program_habits__program_id__programs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_program_habits")),
    )
    op.create_index(
        op.f("ix_program_habits__program_id__position"),
        "program_habits",
        ["program_id", "position"],
        unique=False,
    )
    op.create_table(
        "program_pauses",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("program_id", sa.UUID(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.CheckConstraint(
            "end_date IS NULL OR end_date >= start_date",
            name=op.f("ck_program_pauses__date_order"),
        ),
        sa.ForeignKeyConstraint(
            ["program_id"],
            ["programs.id"],
            name=op.f("fk_program_pauses__program_id__programs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_program_pauses")),
    )
    op.create_index(
        op.f("ix_program_pauses__program_id"),
        "program_pauses",
        ["program_id"],
        unique=False,
    )
    op.create_table(
        "program_day_entries",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("program_day_id", sa.UUID(), nullable=False),
        sa.Column("program_habit_id", sa.UUID(), nullable=False),
        sa.Column("points", sa.SmallInteger(), nullable=False),
        sa.Column("is_rest_day", sa.Boolean(), nullable=False),
        sa.Column("is_done", sa.Boolean(), nullable=True),
        sa.CheckConstraint(
            "points BETWEEN 1 AND 10",
            name=op.f("ck_program_day_entries__points_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["program_day_id"],
            ["program_days.id"],
            name=op.f("fk_program_day_entries__program_day_id__program_days"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["program_habit_id"],
            ["program_habits.id"],
            name=op.f("fk_program_day_entries__program_habit_id__program_habits"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_program_day_entries")),
        sa.UniqueConstraint(
            "program_day_id",
            "program_habit_id",
            name=op.f("uq_program_day_entries__program_day_id__program_habit_id"),
        ),
    )
    op.create_index(
        op.f("ix_program_day_entries__program_habit_id"),
        "program_day_entries",
        ["program_habit_id"],
        unique=False,
    )
    op.create_table(
        "program_habit_targets",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("program_habit_id", sa.UUID(), nullable=False),
        sa.Column("from_week", sa.SmallInteger(), nullable=False),
        sa.Column("target_amount", sa.Integer(), nullable=True),
        sa.Column("target_time", sa.Time(), nullable=True),
        sa.CheckConstraint(
            "(target_amount IS NOT NULL AND target_amount BETWEEN 1 AND 100000 AND target_time IS NULL) OR (target_amount IS NULL AND target_time IS NOT NULL)",
            name=op.f("ck_program_habit_targets__one_target"),
        ),
        sa.CheckConstraint(
            "from_week BETWEEN 1 AND 26",
            name=op.f("ck_program_habit_targets__from_week_bounded"),
        ),
        sa.ForeignKeyConstraint(
            ["program_habit_id"],
            ["program_habits.id"],
            name=op.f("fk_program_habit_targets__program_habit_id__program_habits"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_program_habit_targets")),
        sa.UniqueConstraint(
            "program_habit_id",
            "from_week",
            name=op.f("uq_program_habit_targets__program_habit_id__from_week"),
        ),
    )


def downgrade() -> None:
    op.drop_table("program_habit_targets")
    op.drop_index(
        op.f("ix_program_day_entries__program_habit_id"),
        table_name="program_day_entries",
    )
    op.drop_table("program_day_entries")
    op.drop_index(op.f("ix_program_pauses__program_id"), table_name="program_pauses")
    op.drop_table("program_pauses")
    op.drop_index(
        op.f("ix_program_habits__program_id__position"), table_name="program_habits"
    )
    op.drop_table("program_habits")
    op.drop_table("program_days")
    op.drop_index(
        "uq_programs__one_open_per_account",
        table_name="programs",
        postgresql_where=sa.text("NOT is_closed"),
    )
    op.drop_index(
        op.f("ix_programs__user_account_id__start_date"), table_name="programs"
    )
    op.drop_table("programs")
