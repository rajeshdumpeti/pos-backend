"""Focus: one new table. Nothing existing changes, so the downgrade removes it."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0012_focus"
down_revision = "0011_workout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "focus_rounds",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("plan_item_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("started_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("ended_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("focused_seconds", sa.Integer(), nullable=False),
        sa.Column("planned_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "title IS NULL OR length(title) BETWEEN 1 AND 200",
            name=op.f("ck_focus_rounds__title_bounded"),
        ),
        sa.CheckConstraint(
            "focused_seconds BETWEEN 60 AND 14400",
            name=op.f("ck_focus_rounds__focused_seconds_bounded"),
        ),
        sa.CheckConstraint(
            "planned_minutes BETWEEN 1 AND 240",
            name=op.f("ck_focus_rounds__planned_minutes_bounded"),
        ),
        sa.CheckConstraint(
            "ended_at >= started_at", name=op.f("ck_focus_rounds__time_order")
        ),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_focus_rounds__audit_order")
        ),
        sa.ForeignKeyConstraint(
            ["plan_item_id"],
            ["plan_items.id"],
            name=op.f("fk_focus_rounds__plan_item_id__plan_items"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_focus_rounds__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_focus_rounds")),
    )
    op.create_index(
        op.f("ix_focus_rounds__plan_item_id"), "focus_rounds", ["plan_item_id"]
    )
    op.create_index(
        op.f("ix_focus_rounds__user_account_id__local_date__ended_at"),
        "focus_rounds",
        ["user_account_id", "local_date", "ended_at"],
    )


def downgrade() -> None:
    op.drop_table("focus_rounds")
