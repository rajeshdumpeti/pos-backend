"""Review: three new tables. Nothing existing changes, so the downgrade removes them."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0014_review"
down_revision = "0013_plan_item_moves"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "review_days",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("good_title", sa.String(length=200), nullable=True),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_review_days__audit_order")
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_review_days__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_days")),
        sa.UniqueConstraint(
            "user_account_id",
            "local_date",
            name=op.f("uq_review_days__user_account_id__local_date"),
        ),
    )
    op.create_table(
        "review_left_out",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("observation_code", sa.String(length=32), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_review_left_out__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_left_out")),
        sa.UniqueConstraint(
            "user_account_id",
            "observation_code",
            name=op.f("uq_review_left_out__user_account_id__observation_code"),
        ),
    )
    op.create_table(
        "review_weeks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("proud_key", sa.String(length=80), nullable=True),
        sa.Column("proud_title", sa.String(length=200), nullable=True),
        sa.Column("reason_item_id", sa.UUID(), nullable=True),
        sa.Column("reason_code", sa.String(length=16), nullable=True),
        sa.Column("reason_text", sa.String(length=160), nullable=True),
        sa.Column("note", sa.String(length=400), nullable=True),
        sa.Column("observation_code", sa.String(length=32), nullable=True),
        sa.Column("change_kind", sa.String(length=8), nullable=True),
        sa.Column("change_title", sa.String(length=200), nullable=True),
        sa.Column("change_item_id", sa.UUID(), nullable=True),
        sa.Column(
            "change_item_moved_at", postgresql.TIMESTAMP(timezone=True), nullable=True
        ),
        sa.Column("reviewed_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(change_kind IS NOT NULL AND change_kind IN ('plan','let_go')) = (change_title IS NOT NULL)",
            name=op.f("ck_review_weeks__whole_change"),
        ),
        sa.CheckConstraint(
            "change_kind IS NULL OR change_kind IN ('plan','let_go','none')",
            name=op.f("ck_review_weeks__supported_change"),
        ),
        sa.CheckConstraint(
            "reason_code IS NULL OR reason_code IN ('no_time','how_to_start','no_energy','came_up','not_important')",
            name=op.f("ck_review_weeks__supported_reason"),
        ),
        sa.CheckConstraint(
            "(proud_key IS NULL) = (proud_title IS NULL)",
            name=op.f("ck_review_weeks__whole_star"),
        ),
        sa.CheckConstraint(
            "extract(isodow from week_start) = 1",
            name=op.f("ck_review_weeks__starts_on_monday"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_review_weeks__audit_order")
        ),
        sa.ForeignKeyConstraint(
            ["change_item_id"],
            ["plan_items.id"],
            name=op.f("fk_review_weeks__change_item_id__plan_items"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reason_item_id"],
            ["plan_items.id"],
            name=op.f("fk_review_weeks__reason_item_id__plan_items"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_review_weeks__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_weeks")),
        sa.UniqueConstraint(
            "user_account_id",
            "week_start",
            name=op.f("uq_review_weeks__user_account_id__week_start"),
        ),
    )
    op.create_index(
        op.f("ix_review_weeks__change_item_id"),
        "review_weeks",
        ["change_item_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_review_weeks__reason_item_id"),
        "review_weeks",
        ["reason_item_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("review_weeks")
    op.drop_table("review_left_out")
    op.drop_table("review_days")
