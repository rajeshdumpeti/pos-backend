"""Canonical Alembic target metadata without runtime application imports."""

from app.infrastructure.relational import RELATIONAL_METADATA
from app.infrastructure.authentication import models as authentication_models
from app.infrastructure import (
    onboarding_models,
    planning_models,
    job_models,
    notification_models,
    program_models,
    water_models,
    food_models,
    workout_models,
    focus_models,
    review_models,
)


_ = authentication_models
_ = onboarding_models


target_metadata = RELATIONAL_METADATA


_ = planning_models

_ = job_models


_ = notification_models

_ = program_models

_ = water_models

_ = food_models

_ = workout_models

_ = focus_models

_ = review_models
