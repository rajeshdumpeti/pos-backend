"""Framework-independent rules for the page behind the avatar."""

from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum

MAX_NAME_CHARACTERS = 160
# Agreed by the founder on 2026-12-28: five wrong passwords, then fifteen minutes.
MAX_PASSWORD_TRIES = 5
PASSWORD_LOCK = timedelta(minutes=15)


class ShownWeight(StrEnum):
    """How weights are shown. Stored weights are grams and never change."""

    KILOGRAMS = "kg"
    POUNDS = "lb"


class ProfileError(RuntimeError):
    """Safe base class translated at the HTTP boundary."""


class ProfileDisabledError(ProfileError):
    pass


class ProfileUnavailableError(ProfileError):
    pass


class ProfileValidationError(ProfileError):
    pass


class PasswordIncorrectError(ProfileError):
    def __init__(self, tries_left: int) -> None:
        super().__init__("Password is incorrect")
        self.tries_left = tries_left


class PasswordTriesExceededError(ProfileError):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Password tries were exceeded")
        self.retry_after_seconds = retry_after_seconds


class NewPasswordRejectedError(ProfileError):
    pass


@dataclass(frozen=True, slots=True)
class Profile:
    display_name: str = field(repr=False)
    email: str = field(repr=False)
    # None until the person has chosen units at sign-up.
    weight_unit: ShownWeight | None
    # People who joined with Google have no password. They confirm with Google instead.
    has_password: bool = True
    google_connected: bool = False


@dataclass(frozen=True, slots=True)
class DeletionSummary:
    """What will be gone. Counts only, never a title."""

    tasks: int
    workouts: int
    water_days: int
    focus_minutes: int
    reviews: int
    programs: int
    food_days: int


def clean_name(value: str) -> str:
    """The same rule as at sign-up."""
    name = value.strip()
    if not name or len(name) > MAX_NAME_CHARACTERS:
        raise ProfileValidationError("Name is invalid")
    return name
