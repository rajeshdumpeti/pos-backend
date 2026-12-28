"""Moved tasks: one new table. Nothing existing changes, so the downgrade removes it."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0013_plan_item_moves"
down_revision = "0012_focus"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "plan_item_moves",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("plan_item_id", sa.UUID(), nullable=False),
        sa.Column("from_date", sa.Date(), nullable=False),
        sa.Column("to_date", sa.Date(), nullable=False),
        sa.Column("from_start_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("to_start_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("moved_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "from_date <> to_date OR from_start_at IS DISTINCT FROM to_start_at",
            name=op.f("ck_plan_item_moves__really_moved"),
        ),
        sa.ForeignKeyConstraint(
            ["plan_item_id"],
            ["plan_items.id"],
            name=op.f("fk_plan_item_moves__plan_item_id__plan_items"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_plan_item_moves__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plan_item_moves")),
    )
    op.create_index(
        op.f("ix_plan_item_moves__plan_item_id"), "plan_item_moves", ["plan_item_id"]
    )
    op.create_index(
        op.f("ix_plan_item_moves__user_account_id__moved_at"),
        "plan_item_moves",
        ["user_account_id", "moved_at"],
    )


def downgrade() -> None:
    op.drop_table("plan_item_moves")
