"""Onboarding: what a person tells about themselves, and which pages they finished.

Finishing needs only the unit now. Life areas and currency are no longer asked. Nobody's answers
change, and everybody who had finished stays finished.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018_onboarding_about_you"
down_revision = "0017_workout_steps"
branch_labels = None
depends_on = None

_TABLE = "onboarding_states"
_UNIT = "unit_system IS NOT NULL AND unit_system_confirmed = true"
_OLD = (
    "jsonb_typeof(priority_life_areas) = 'array' AND "
    "jsonb_array_length(priority_life_areas) > 0 AND "
    f"{_UNIT} AND currency IS NOT NULL AND currency_confirmed = true"
)


def _finished_needs(facts: str) -> None:
    name = op.f(f"ck_{_TABLE}__completed_state_has_required_facts")
    op.drop_constraint(name, _TABLE, type_="check")
    op.create_check_constraint(name, _TABLE, f"completed_at IS NULL OR ({facts})")


def upgrade() -> None:
    for name, empty, purpose, kind in (
        ("about_you", "'{}'::jsonb", "about_you_is_object", "object"),
        ("finished_steps", "'[]'::jsonb", "finished_steps_is_array", "array"),
    ):
        op.add_column(
            _TABLE,
            sa.Column(
                name,
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text(empty),
            ),
        )
        op.create_check_constraint(
            op.f(f"ck_{_TABLE}__{purpose}"), _TABLE, f"jsonb_typeof({name}) = '{kind}'"
        )
    _finished_needs(_UNIT)


def downgrade() -> None:
    # The older code asks for life areas and a currency. Whoever finished without them is asked
    # again, instead of getting answers they never gave.
    op.execute(
        f"UPDATE {_TABLE} SET completed_at = NULL "
        f"WHERE completed_at IS NOT NULL AND NOT ({_OLD})"
    )
    _finished_needs(_OLD)
    for name, purpose in (
        ("finished_steps", "finished_steps_is_array"),
        ("about_you", "about_you_is_object"),
    ):
        op.drop_constraint(op.f(f"ck_{_TABLE}__{purpose}"), _TABLE, type_="check")
        op.drop_column(_TABLE, name)
