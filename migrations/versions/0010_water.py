"""Water: one new table. Nothing existing changes, so the downgrade removes it."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0010_water"
down_revision = "0009_programs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "water_days",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("glass_mask", sa.SmallInteger(), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "glass_mask BETWEEN 1 AND 255",
            name=op.f("ck_water_days__glass_mask_bounded"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_water_days__audit_order")
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_water_days__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_water_days")),
        sa.UniqueConstraint(
            "user_account_id",
            "local_date",
            name=op.f("uq_water_days__user_account_id__local_date"),
        ),
    )


def downgrade() -> None:
    op.drop_table("water_days")
