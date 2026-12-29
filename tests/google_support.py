"""A small Google for tests: real RS256 signatures, no network."""

from datetime import UTC, datetime, timedelta
import json

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
from jwt.algorithms import RSAAlgorithm

from app.infrastructure.authentication.google_identity import (
    GoogleIdTokenVerifier,
    GoogleKeys,
)

SERVER = "111-server.apps.googleusercontent.com"
IPHONE = "111-iphone.apps.googleusercontent.com"
CLIENTS = (SERVER, IPHONE)
UNSIGNED = object()


class FakeGoogle:
    def __init__(self):
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.key_id, self.fetches, self.away, self.time = "key-1", 0, False, 0.0
        self.keys = GoogleKeys(self.fetch, lambda: self.time)
        self.verifier = GoogleIdTokenVerifier(CLIENTS, self.keys)

    def fetch(self):
        self.fetches += 1
        if self.away:
            raise httpx.ConnectError("offline")
        public = json.loads(RSAAlgorithm.to_jwk(self.private.public_key()))
        return {"keys": [{**public, "kid": self.key_id, "alg": "RS256"}]}, 3600

    def proof(self, *, key=None, headers=None, algorithm="RS256", drop=(), **claims):
        now = datetime.now(UTC)
        body = {
            "iss": "https://accounts.google.com",
            "aud": SERVER,
            "azp": IPHONE,
            "sub": "google-person-1",
            "email": "person@example.com",
            "email_verified": True,
            "name": "Google Person",
            "iat": now,
            "exp": now + timedelta(hours=1),
            **claims,
        }
        for name in drop:
            del body[name]
        return jwt.encode(
            body,
            None if key is UNSIGNED else key or self.private,
            algorithm=algorithm,
            headers={"kid": self.key_id, **(headers or {})},
        )
