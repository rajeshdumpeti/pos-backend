"""Food: four new tables. Nothing existing changes, so the downgrade removes them."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0019_food"
down_revision = "0018_onboarding_about_you"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "food_entries",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("meal_code", sa.String(length=16), nullable=False),
        sa.Column("eaten_minute", sa.SmallInteger(), nullable=False),
        sa.Column("food_reference", sa.String(length=80), nullable=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("picture_code", sa.String(length=16), nullable=False),
        sa.Column("unit_name", sa.String(length=24), nullable=False),
        sa.Column("unit_name_many", sa.String(length=24), nullable=False),
        sa.Column("unit_milligrams", sa.Integer(), nullable=True),
        sa.Column("quantity_milli", sa.Integer(), nullable=False),
        sa.Column("is_in_grams", sa.Boolean(), nullable=False),
        sa.Column("energy_calories", sa.Integer(), nullable=True),
        sa.Column("protein_milligrams", sa.Integer(), nullable=True),
        sa.Column("carbs_milligrams", sa.Integer(), nullable=True),
        sa.Column("fat_milligrams", sa.Integer(), nullable=True),
        sa.Column("fiber_milligrams", sa.Integer(), nullable=True),
        sa.Column("numbers_from", sa.String(length=16), nullable=False),
        sa.Column("source_code", sa.String(length=16), nullable=False),
        sa.Column("note", sa.String(length=120), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "meal_code IN ('breakfast','lunch','dinner','snack')",
            name=op.f("ck_food_entries__supported_meal"),
        ),
        sa.CheckConstraint(
            "numbers_from IN ('list','estimate','label','own')",
            name=op.f("ck_food_entries__supported_numbers"),
        ),
        sa.CheckConstraint(
            "source_code IN ('search','voice','again')",
            name=op.f("ck_food_entries__supported_source"),
        ),
        sa.CheckConstraint(
            "NOT is_in_grams OR unit_milligrams IS NOT NULL",
            name=op.f("ck_food_entries__grams_need_weight"),
        ),
        sa.CheckConstraint(
            "eaten_minute BETWEEN 0 AND 1439",
            name=op.f("ck_food_entries__minute_of_day"),
        ),
        sa.CheckConstraint(
            "energy_calories >= 0 AND protein_milligrams >= 0 AND carbs_milligrams >= 0 AND fat_milligrams >= 0 AND fiber_milligrams >= 0",
            name=op.f("ck_food_entries__nutrients_not_negative"),
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0", name=op.f("ck_food_entries__name_filled")
        ),
        sa.CheckConstraint(
            "quantity_milli BETWEEN 1 AND 1000000",
            name=op.f("ck_food_entries__quantity_bounded"),
        ),
        sa.CheckConstraint(
            "unit_milligrams > 0", name=op.f("ck_food_entries__unit_weight_positive")
        ),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_food_entries__audit_order")
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_food_entries__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_food_entries")),
    )
    op.create_index(
        op.f("ix_food_entries__user_account_id__local_date"),
        "food_entries",
        ["user_account_id", "local_date"],
        unique=False,
    )
    op.create_table(
        "food_own_foods",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("unit_name", sa.String(length=24), nullable=False),
        sa.Column("unit_milligrams", sa.Integer(), nullable=True),
        sa.Column("energy_calories", sa.Integer(), nullable=True),
        sa.Column("protein_milligrams", sa.Integer(), nullable=True),
        sa.Column("carbs_milligrams", sa.Integer(), nullable=True),
        sa.Column("fat_milligrams", sa.Integer(), nullable=True),
        sa.Column("fiber_milligrams", sa.Integer(), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "energy_calories >= 0 AND protein_milligrams >= 0 AND carbs_milligrams >= 0 AND fat_milligrams >= 0 AND fiber_milligrams >= 0",
            name=op.f("ck_food_own_foods__nutrients_not_negative"),
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0", name=op.f("ck_food_own_foods__name_filled")
        ),
        sa.CheckConstraint(
            "unit_milligrams > 0", name=op.f("ck_food_own_foods__unit_weight_positive")
        ),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_food_own_foods__audit_order")
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_food_own_foods__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_food_own_foods")),
    )
    op.create_index(
        op.f("ix_food_own_foods__user_account_id"),
        "food_own_foods",
        ["user_account_id"],
        unique=False,
    )
    op.create_table(
        "food_saved_meals",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("items", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "jsonb_typeof(items) = 'array'",
            name=op.f("ck_food_saved_meals__items_is_array"),
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0", name=op.f("ck_food_saved_meals__name_filled")
        ),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_food_saved_meals__audit_order")
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_food_saved_meals__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_food_saved_meals")),
    )
    op.create_index(
        op.f("ix_food_saved_meals__user_account_id"),
        "food_saved_meals",
        ["user_account_id"],
        unique=False,
    )
    op.create_table(
        "food_settings",
        sa.Column("user_account_id", sa.UUID(), nullable=False),
        sa.Column("calorie_goal", sa.Integer(), nullable=False),
        sa.Column("protein_goal_grams", sa.SmallInteger(), nullable=False),
        sa.Column("fiber_goal_grams", sa.SmallInteger(), nullable=False),
        sa.Column("are_calories_hidden", sa.Boolean(), nullable=False),
        sa.Column("avoided", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("favorites", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "jsonb_typeof(avoided) = 'array' AND jsonb_typeof(favorites) = 'array'",
            name=op.f("ck_food_settings__lists_are_arrays"),
        ),
        sa.CheckConstraint(
            "calorie_goal BETWEEN 1200 AND 6000",
            name=op.f("ck_food_settings__calorie_goal"),
        ),
        sa.CheckConstraint(
            "fiber_goal_grams BETWEEN 5 AND 80",
            name=op.f("ck_food_settings__fiber_goal"),
        ),
        sa.CheckConstraint(
            "protein_goal_grams BETWEEN 20 AND 300",
            name=op.f("ck_food_settings__protein_goal"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at", name=op.f("ck_food_settings__audit_order")
        ),
        sa.ForeignKeyConstraint(
            ["user_account_id"],
            ["user_accounts.id"],
            name=op.f("fk_food_settings__user_account_id__user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_account_id", name=op.f("pk_food_settings")),
    )


def downgrade() -> None:
    op.drop_table("food_settings")
    op.drop_index(
        op.f("ix_food_saved_meals__user_account_id"), table_name="food_saved_meals"
    )
    op.drop_table("food_saved_meals")
    op.drop_index(
        op.f("ix_food_own_foods__user_account_id"), table_name="food_own_foods"
    )
    op.drop_table("food_own_foods")
    op.drop_index(
        op.f("ix_food_entries__user_account_id__local_date"), table_name="food_entries"
    )
    op.drop_table("food_entries")
