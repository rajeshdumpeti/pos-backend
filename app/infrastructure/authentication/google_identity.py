"""Checks Google's signed proof (an OpenID Connect ID token) with Google's public keys.

The keys are fetched rarely and kept in memory, so a sign-in normally asks Google nothing and costs
nothing. No secret is involved: POS only checks signatures.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
import re
from threading import Lock
import time
from typing import Any

import httpx
import jwt

from app.domain.google_sign_in import (
    MAX_PROOF_AGE,
    MAX_SUBJECT_CHARACTERS,
    GoogleCredentialInvalidError,
    GoogleIdentity,
    GoogleUnavailableError,
)

GOOGLE_KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
_CLOCK_SKEW_SECONDS = 60
_SHORTEST_CACHE, _LONGEST_CACHE = 300, 86_400
# An unknown key asks Google again, but strangers sending nonsense can't make us do it all day.
_REFETCH_PAUSE = 60

KeyDocument = Mapping[str, Any]


def fetch_google_keys() -> tuple[KeyDocument, int]:
    """The public keys and for how many seconds Google says they are good."""
    response = httpx.get(GOOGLE_KEYS_URL, timeout=3.0, follow_redirects=False)
    response.raise_for_status()
    age = re.search(r"max-age=(\d{1,8})", response.headers.get("cache-control", ""))
    return response.json(), int(age.group(1)) if age else _SHORTEST_CACHE


class GoogleKeys:
    """Google's current keys. Thread-safe; at most one request to Google at a time."""

    def __init__(
        self,
        fetch: Callable[[], tuple[KeyDocument, int]] = fetch_google_keys,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._now = monotonic
        self._lock = Lock()
        self._keys: dict[str, jwt.PyJWK] = {}
        self._good_until = float("-inf")
        self._keep_until = float("-inf")
        self._asked_at = float("-inf")

    def get(self, key_id: str) -> jwt.PyJWK:
        with self._lock:
            now = self._now()
            key = self._keys.get(key_id)
            if key is not None and now < self._good_until:
                return key
            if now - self._asked_at >= _REFETCH_PAUSE:
                self._asked_at = now
                try:
                    self._refresh(now)
                except (httpx.HTTPError, ValueError, KeyError, TypeError, jwt.PyJWTError):
                    # Google is briefly away: keys from the last day still sign people in.
                    if key is not None and now < self._keep_until:
                        return key
                    self._asked_at = float("-inf")
                    raise GoogleUnavailableError("Google keys are unavailable") from None
                key = self._keys.get(key_id)
            elif now >= self._keep_until:
                raise GoogleUnavailableError("Google keys are unavailable")
            if key is None:
                raise GoogleCredentialInvalidError("Google proof is invalid")
            return key

    def _refresh(self, now: float) -> None:
        document, seconds = self._fetch()
        keys = {
            entry["kid"]: jwt.PyJWK(entry, algorithm="RS256")
            for entry in document["keys"]
            if entry.get("kty") == "RSA"
        }
        if not keys:
            raise ValueError("No usable keys")
        self._keys = keys
        self._good_until = now + min(max(seconds, _SHORTEST_CACHE), _LONGEST_CACHE)
        self._keep_until = now + _LONGEST_CACHE


class GoogleIdTokenVerifier:
    def __init__(
        self,
        client_ids: tuple[str, ...],
        keys: GoogleKeys | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not client_ids:
            raise ValueError("At least one Google client ID is required")
        self._client_ids = client_ids
        self._keys = keys or GoogleKeys()
        self._clock = clock or (lambda: datetime.now(UTC))

    def verify(self, id_token: str) -> GoogleIdentity:
        try:
            header = jwt.get_unverified_header(id_token)
            key_id = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(key_id, str):
                raise GoogleCredentialInvalidError("Google proof is invalid")
            claims = jwt.decode(
                id_token,
                self._keys.get(key_id),
                algorithms=["RS256"],
                audience=list(self._client_ids),
                issuer=list(GOOGLE_ISSUERS),
                leeway=_CLOCK_SKEW_SECONDS,
                options={"require": ["iss", "aud", "sub", "iat", "exp"]},
            )
        except (jwt.PyJWTError, ValueError):
            raise GoogleCredentialInvalidError("Google proof is invalid") from None
        return self._identity(claims)

    def _identity(self, claims: Mapping[str, Any]) -> GoogleIdentity:
        subject, email, name = claims["sub"], claims.get("email"), claims.get("name")
        audience, party = claims["aud"], claims.get("azp")
        issued = claims["iat"]
        if (
            not isinstance(audience, str)
            or (party is not None and party not in self._client_ids)
            or not isinstance(subject, str)
            or not 1 <= len(subject) <= MAX_SUBJECT_CHARACTERS
            or not isinstance(email, str)
            # Google's own server libraries send a boolean, older ones the word.
            or claims.get("email_verified") not in (True, "true")
            or isinstance(issued, bool)
            or not isinstance(issued, int | float)
        ):
            raise GoogleCredentialInvalidError("Google proof is invalid")
        issued_at = datetime.fromtimestamp(issued, UTC)
        if self._clock() - issued_at > MAX_PROOF_AGE:
            raise GoogleCredentialInvalidError("Google proof is too old")
        return GoogleIdentity(
            subject=subject,
            email=email,
            name=name if isinstance(name, str) else None,
            issued_at=issued_at,
        )
