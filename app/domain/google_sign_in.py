"""Framework-independent rules for signing in with Google."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

# Google signs a proof for an hour. POS takes only a fresh one, so an old copy is worth nothing.
MAX_PROOF_AGE = timedelta(minutes=10)
MAX_SUBJECT_CHARACTERS = 255


class GoogleSignInError(RuntimeError):
    """Base of every safe Google sign-in failure. Messages never carry submitted input."""


class GoogleSignInDisabledError(GoogleSignInError):
    pass


class GoogleUnavailableError(GoogleSignInError):
    """Google's keys or a dependency of ours could not be reached."""


class GoogleCredentialInvalidError(GoogleSignInError):
    """The proof is not from Google, not for POS, too old, or has no confirmed email."""


class GoogleSignUpRequiredError(GoogleSignInError):
    """Nobody uses this Google account or its email here. Creating one needs a clear yes."""


class GooglePasswordRequiredError(GoogleSignInError):
    """The email already has a POS account. Its password connects the two, once."""


class GooglePasswordIncorrectError(GoogleSignInError):
    pass


class GooglePasswordTriesExceededError(GoogleSignInError):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Password tries were exceeded")
        self.retry_after_seconds = max(1, min(3600, retry_after_seconds))


class GoogleAccountMismatchError(GoogleSignInError):
    """A real Google proof, but of another person than the one who is signed in."""


@dataclass(frozen=True, slots=True)
class GoogleIdentity:
    """What a verified proof says. The subject is the identity; the email can change."""

    subject: str = field(repr=False)
    email: str = field(repr=False)
    name: str | None = field(repr=False)
    issued_at: datetime
