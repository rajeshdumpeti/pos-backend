"""Closed HTTP contracts for Profile v1."""

from pydantic import ConfigDict, Field, SecretStr, model_validator

from app.api.google_sign_in_schemas import GOOGLE_ID_TOKEN
from app.api.planning_schemas import ClosedSchema
from app.api.schemas import ErrorResponse
from app.domain.profile import (
    MAX_NAME_CHARACTERS,
    MAX_PASSWORD_TRIES,
    DeletionSummary,
    Profile,
    ShownWeight,
)
from app.domain.registration import PASSWORD_MAX_CHARACTERS, PASSWORD_MIN_CHARACTERS

_WRITE_ONLY = {"writeOnly": True}


class PasswordInput(ClosedSchema):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ProfileResponse(ClosedSchema):
    display_name: str = Field(repr=False)
    email: str = Field(repr=False)
    weight_unit: ShownWeight | None = Field(
        description="How weights are shown. Null until units were chosen at sign-up."
    )
    has_password: bool = Field(
        description="False for people who joined with Google: they confirm with Google."
    )
    google_connected: bool

    @classmethod
    def build(cls, profile: Profile) -> "ProfileResponse":
        return cls(
            display_name=profile.display_name,
            email=profile.email,
            weight_unit=profile.weight_unit,
            has_password=profile.has_password,
            google_connected=profile.google_connected,
        )


class ChangeProfileRequest(ClosedSchema):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    display_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_NAME_CHARACTERS,
        strict=True,
        repr=False,
    )
    weight_unit: ShownWeight | None = None

    @model_validator(mode="after")
    def something(self) -> "ChangeProfileRequest":
        if self.display_name is None and self.weight_unit is None:
            raise ValueError("Send at least one field")
        return self


class AccountDeletionSummaryResponse(ClosedSchema):
    """Counts only, never a title."""

    tasks: int = Field(ge=0)
    workouts: int = Field(ge=0)
    water_days: int = Field(ge=0)
    focus_minutes: int = Field(ge=0)
    reviews: int = Field(ge=0)
    programs: int = Field(ge=0)
    food_days: int = Field(ge=0)

    @classmethod
    def build(cls, summary: DeletionSummary) -> "AccountDeletionSummaryResponse":
        return cls(
            tasks=summary.tasks,
            workouts=summary.workouts,
            water_days=summary.water_days,
            focus_minutes=summary.focus_minutes,
            reviews=summary.reviews,
            programs=summary.programs,
            food_days=summary.food_days,
        )


class ChangeAccountPasswordRequest(PasswordInput):
    current_password: SecretStr = Field(
        min_length=1,
        max_length=PASSWORD_MAX_CHARACTERS,
        json_schema_extra=_WRITE_ONLY,
    )
    new_password: SecretStr = Field(
        min_length=PASSWORD_MIN_CHARACTERS,
        max_length=PASSWORD_MAX_CHARACTERS,
        json_schema_extra=_WRITE_ONLY,
    )


class DeleteAccountRequest(PasswordInput):
    """Exactly one of the two."""

    password: SecretStr | None = Field(
        default=None,
        min_length=1,
        max_length=PASSWORD_MAX_CHARACTERS,
        json_schema_extra=_WRITE_ONLY,
    )
    google_id_token: SecretStr | None = Field(
        default=None,
        description="A fresh ID token of the connected Google account.",
        **GOOGLE_ID_TOKEN,
    )

    @model_validator(mode="after")
    def one_confirmation(self) -> "DeleteAccountRequest":
        if (self.password is None) == (self.google_id_token is None):
            raise ValueError("Send the password or the Google ID token")
        return self


class PasswordRefusedResponse(ErrorResponse):
    tries_left: int | None = Field(
        default=None,
        ge=1,
        lt=MAX_PASSWORD_TRIES,
        description="Only with password_incorrect: how many tries are left.",
    )
