"""Packaged foods: one new table with public data. It starts empty.

Fill it with scripts/import_food_products.py. The downgrade removes it.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0020_food_products"
down_revision = "0019_food"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "food_products",
        sa.Column("gtin", sa.String(length=14), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("search_text", sa.String(length=160), nullable=False),
        sa.Column("search_vector", postgresql.TSVECTOR(), nullable=False),
        sa.Column("picture_code", sa.String(length=16), nullable=False),
        sa.Column("unit_name", sa.String(length=24), nullable=False),
        sa.Column("unit_name_many", sa.String(length=24), nullable=False),
        sa.Column("unit_milligrams", sa.Integer(), nullable=True),
        sa.Column("energy_calories", sa.Integer(), nullable=True),
        sa.Column("protein_milligrams", sa.Integer(), nullable=True),
        sa.Column("carbs_milligrams", sa.Integer(), nullable=True),
        sa.Column("fat_milligrams", sa.Integer(), nullable=True),
        sa.Column("fiber_milligrams", sa.Integer(), nullable=True),
        sa.Column("label_year", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(
            "gtin ~ '^[0-9]{1,14}$'", name=op.f("ck_food_products__gtin_digits")
        ),
        sa.CheckConstraint(
            "length(btrim(name)) > 0", name=op.f("ck_food_products__name_filled")
        ),
        sa.CheckConstraint(
            "energy_calories >= 0 AND protein_milligrams >= 0 AND carbs_milligrams >= 0 "
            "AND fat_milligrams >= 0 AND fiber_milligrams >= 0",
            name=op.f("ck_food_products__nutrients_not_negative"),
        ),
        sa.PrimaryKeyConstraint("gtin", name=op.f("pk_food_products")),
    )
    op.create_index(
        op.f("ix_food_products__search_vector"),
        "food_products",
        ["search_vector"],
        unique=False,
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_food_products__search_vector"), table_name="food_products")
    op.drop_table("food_products")
