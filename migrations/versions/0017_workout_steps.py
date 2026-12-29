"""Workout: a set can be counted in steps, so "Walk, 6,000 steps" can be planned and done.

No table and no column changes. Only the checks become wider, so every row stays as it is.
"""

from alembic import op

revision = "0017_workout_steps"
down_revision = "0016_workout_day_setup"
branch_labels = None
depends_on = None

_BEFORE = "'load_reps','reps','seconds','minutes'"
_MEASURED = (
    "workout_plan_exercises",
    "workout_entries",
    "workout_setup_exercises",
)


def _allow(measures: str, most: int) -> None:
    def replace(table: str, purpose: str, rule: str) -> None:
        name = op.f(f"ck_{table}__{purpose}")
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, rule)

    for table in _MEASURED:
        replace(table, "supported_measure", f"measure_kind IN ({measures})")
    for table in (
        "workout_plan_exercises",
        "workout_setup_exercises",
        "workout_next_targets",
    ):
        replace(table, "target_amount_bounded", f"target_amount BETWEEN 1 AND {most}")
    replace(
        "workout_entries",
        "targets_bounded",
        f"target_amount BETWEEN 1 AND {most} AND goal_amount BETWEEN 1 AND {most}",
    )
    replace(
        "workout_sets",
        "amount_bounded",
        f"amount IS NULL OR amount BETWEEN 1 AND {most}",
    )
    replace(
        "workout_setup_exercises",
        "set_amounts_bounded",
        "set_amounts IS NULL OR (cardinality(set_amounts) = set_count"
        f" AND 1 <= ALL (set_amounts) AND {most} >= ALL (set_amounts)"
        " AND array_position(set_amounts, NULL) IS NULL)",
    )


def upgrade() -> None:
    _allow(f"{_BEFORE},'steps'", 30_000)


def downgrade() -> None:
    # The older code does not know steps. About 100 steps are one minute of walking, so a walk
    # stays in the plan and in the history instead of being deleted.
    minutes = "greatest(1, {0} / 100)"
    op.execute(
        f"UPDATE workout_sets SET amount = {minutes.format('amount')} "
        "FROM workout_entries WHERE workout_entries.id = workout_sets.workout_entry_id "
        "AND workout_entries.measure_kind = 'steps' AND amount IS NOT NULL"
    )
    # Next targets carry no measure of their own.
    op.execute(
        f"UPDATE workout_next_targets SET target_amount = {minutes.format('target_amount')} "
        "WHERE target_amount > 3600"
    )
    op.execute(
        f"UPDATE workout_entries SET target_amount = {minutes.format('target_amount')}, "
        f"goal_amount = {minutes.format('goal_amount')}, measure_kind = 'minutes' "
        "WHERE measure_kind = 'steps'"
    )
    op.execute(
        f"UPDATE workout_plan_exercises SET target_amount = {minutes.format('target_amount')}, "
        "measure_kind = 'minutes' WHERE measure_kind = 'steps'"
    )
    op.execute(
        f"UPDATE workout_setup_exercises SET target_amount = {minutes.format('target_amount')}, "
        "set_amounts = NULL, measure_kind = 'minutes' WHERE measure_kind = 'steps'"
    )
    _allow(_BEFORE, 3_600)
