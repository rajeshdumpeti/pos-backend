"""Closed HTTP contract for signing in with Google."""

from pydantic import Field, SecretStr, model_validator

from app.api.authentication_schemas import AuthenticationRequest
from app.domain.registration import PASSWORD_MAX_CHARACTERS

# Google's proofs are about 1,200 characters. This leaves room and still bounds the work.
GOOGLE_ID_TOKEN = {
    "min_length": 100,
    "max_length": 4096,
    "json_schema_extra": {"writeOnly": True},
}


class GoogleSignInRequest(AuthenticationRequest):
    id_token: SecretStr = Field(
        description="The ID token the Google SDK returned a moment ago.",
        **GOOGLE_ID_TOKEN,
    )
    password: SecretStr | None = Field(
        default=None,
        min_length=1,
        max_length=PASSWORD_MAX_CHARACTERS,
        description="Only after google_password_required: connects the existing account.",
        json_schema_extra={"writeOnly": True},
    )
    create_account: bool = Field(
        default=False,
        description="Only after google_sign_up_required and a clear yes from the person.",
    )
    terms_accepted: bool | None = Field(
        default=None,
        description="With create_account, exactly as in RegistrationRequest.",
    )
    privacy_accepted: bool | None = Field(
        default=None,
        description="With create_account, exactly as in RegistrationRequest.",
    )
    terms_version: str | None = Field(default=None, min_length=1, max_length=64)
    privacy_version: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def one_step_at_a_time(self) -> "GoogleSignInRequest":
        if self.create_account and self.password is not None:
            raise ValueError("Create an account or connect one, not both")
        return self
