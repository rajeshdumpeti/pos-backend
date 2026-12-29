"""Google sign-in: the proof, the HTTP contract, the off switch and privacy."""

from datetime import UTC, datetime, timedelta
import json
import logging
from unittest.mock import MagicMock
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import pytest

from app.application.account_eligibility import AccountUnavailableError
from app.application.session_lifecycle import SessionTokenResult
from app.config import load_settings
from app.domain.google_sign_in import (
    GoogleAccountMismatchError,
    GoogleCredentialInvalidError,
    GooglePasswordIncorrectError,
    GooglePasswordRequiredError,
    GooglePasswordTriesExceededError,
    GoogleSignUpRequiredError,
    GoogleUnavailableError,
)
from app.main import create_app
from tests.google_support import CLIENTS, IPHONE, UNSIGNED, FakeGoogle
from tests.test_profile import AUTH, Sessions

PATH = "/api/v1/auth/google/sessions"
ON = {"GOOGLE_SIGN_IN_ENABLED": "true", "GOOGLE_CLIENT_IDS": ", ".join(CLIENTS)}
TOKEN = "t" * 200
NOW = datetime(2027, 1, 18, 14, tzinfo=UTC)


@pytest.fixture(scope="module")
def google():
    return FakeGoogle()


def client(service=None, settings=ON, **parts):
    app = create_app(
        load_settings(settings), google_sign_in_service=service, **parts
    )
    return TestClient(app, raise_server_exceptions=False)


def test_a_real_proof_is_read(google):
    person = google.verifier.verify(google.proof())
    assert (person.subject, person.email, person.name) == (
        "google-person-1",
        "person@example.com",
        "Google Person",
    )
    assert "person@example.com" not in repr(person)
    same = google.verifier.verify(
        google.proof(iss="accounts.google.com", aud=IPHONE, email_verified="true")
    )
    assert same.subject == person.subject
    assert google.verifier.verify(google.proof(drop=["name", "azp"])).name is None


def long_ago(**ago):
    return datetime.now(UTC) - timedelta(**ago)


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "222-other.apps.googleusercontent.com"},
        {"aud": list(CLIENTS)},
        {"azp": "222-other.apps.googleusercontent.com"},
        {"iss": "https://accounts.example.com"},
        {"email_verified": False},
        {"email_verified": None},
        {"email": None},
        {"sub": ""},
        {"sub": "x" * 256},
        {"exp": long_ago(minutes=5), "iat": long_ago(minutes=9)},
        {"iat": long_ago(minutes=11)},
        {"iat": datetime.now(UTC) + timedelta(hours=1)},
        {"drop": ["sub"]},
        {"drop": ["email_verified"]},
        {"drop": ["iat"]},
        {"drop": ["exp"]},
    ],
)
def test_other_proofs_are_refused(google, claims):
    with pytest.raises(GoogleCredentialInvalidError):
        google.verifier.verify(google.proof(**claims))


def test_forged_signatures_are_refused(google):
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = [
        google.proof(key=stranger),
        google.proof(key="s" * 64, algorithm="HS256"),
        google.proof(key=UNSIGNED, algorithm="none"),
        google.proof()[:-6] + "AAAAAA",
        "not a token at all",
        "",
    ]
    for proof in forged:
        with pytest.raises(GoogleCredentialInvalidError):
            google.verifier.verify(proof)


def test_keys_are_asked_for_rarely_and_survive_a_short_outage():
    google = FakeGoogle()
    for _ in range(5):
        google.verifier.verify(google.proof())
    assert google.fetches == 1
    # Strangers with invented key IDs can't make us ask Google again and again.
    for index in range(20):
        with pytest.raises(GoogleCredentialInvalidError):
            google.verifier.verify(google.proof(headers={"kid": f"made-up-{index}"}))
    assert google.fetches == 1
    # Google changes its keys.
    google.time += 120
    google.key_id = "key-2"
    google.verifier.verify(google.proof())
    assert google.fetches == 2
    # Google is away: the known key works for a day, an unknown one is "try later".
    google.time, google.away = google.time + 7200, True
    google.verifier.verify(google.proof())
    google.time += 90_000
    with pytest.raises(GoogleUnavailableError):
        google.verifier.verify(google.proof())
    google.away = False
    google.verifier.verify(google.proof())


def test_off_by_default():
    assert load_settings({}).google_sign_in_enabled is False
    answer = client(MagicMock(), {}).post(PATH, json={"id_token": TOKEN})
    assert (answer.status_code, answer.json()["code"]) == (
        404,
        "google_sign_in_not_enabled",
    )


def test_settings_are_checked_and_never_repeated():
    with pytest.raises(ValueError):
        load_settings({"GOOGLE_SIGN_IN_ENABLED": "true"})
    with pytest.raises(ValueError) as error:
        load_settings({"GOOGLE_CLIENT_IDS": "GOCSPX-a-secret"})
    assert "GOCSPX" not in str(error.value)
    assert load_settings(ON).google_client_ids == CLIENTS


def test_without_a_database_the_server_says_so():
    answer = client().post(PATH, json={"id_token": TOKEN})
    assert (answer.status_code, answer.json()["code"]) == (
        503,
        "dependency_unavailable",
    )


def test_the_answer_is_an_ordinary_session():
    service = MagicMock()
    service.sign_in.return_value = SessionTokenResult(
        "access", "refresh", "Bearer", NOW, NOW, uuid4(), uuid4(), True
    )
    legal = {
        "terms_accepted": True,
        "privacy_accepted": True,
        "terms_version": "t1",
        "privacy_version": "p1",
    }
    answer = client(service).post(
        PATH, json={"id_token": TOKEN, "create_account": True, **legal}
    )
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    assert answer.json()["onboarding_required"] is True
    command = service.sign_in.call_args.args[0]
    assert command.create_account and command.password is None
    assert command.legal.fields_supplied == set(legal)
    assert TOKEN not in repr(command)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"id_token": "short"},
        {"id_token": "x" * 4097},
        {"id_token": TOKEN, "email": "me@example.com"},
        {"id_token": TOKEN, "password": ""},
        {"id_token": TOKEN, "password": "a password", "create_account": True},
    ],
)
def test_bad_requests(body):
    service = MagicMock()
    answer = client(service).post(PATH, json=body)
    assert answer.status_code == 422
    assert TOKEN not in answer.text
    service.sign_in.assert_not_called()


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (GoogleCredentialInvalidError(TOKEN), 400, "google_credential_invalid"),
        (GoogleSignUpRequiredError(TOKEN), 409, "google_sign_up_required"),
        (GooglePasswordRequiredError(TOKEN), 409, "google_password_required"),
        (GooglePasswordIncorrectError(TOKEN), 403, "google_password_incorrect"),
        (GooglePasswordTriesExceededError(120), 429, "rate_limited"),
        (GoogleUnavailableError(TOKEN), 503, "dependency_unavailable"),
        (AccountUnavailableError(TOKEN), 403, "account_unavailable"),
        (RuntimeError(TOKEN), 500, "internal_server_error"),
    ],
)
def test_failures_are_safe_and_never_a_lost_session(error, status, code, caplog):
    caplog.set_level(logging.DEBUG)
    service = MagicMock()
    service.sign_in.side_effect = error
    answer = client(service).post(PATH, json={"id_token": TOKEN})
    assert (answer.status_code, answer.json()["code"]) == (status, code)
    if status == 429:
        assert answer.headers["retry-after"] == "120"
    assert TOKEN not in answer.text + caplog.text


def test_one_address_can_only_try_so_often():
    service = MagicMock()
    service.sign_in.side_effect = GoogleCredentialInvalidError("no")
    web = client(service, {**ON, "AUTH_LIMIT_GOOGLE_SIGN_IN_SOURCE": "3"})
    codes = [web.post(PATH, json={"id_token": TOKEN}).status_code for _ in range(5)]
    assert codes == [400, 400, 400, 429, 429]


@pytest.mark.parametrize(
    ("body", "used"),
    [
        ({"password": "secret words"}, "delete_account"),
        ({"google_id_token": TOKEN}, "delete_account_with_google"),
    ],
)
def test_deleting_takes_exactly_one_confirmation(body, used):
    service = MagicMock()
    web = client(
        settings={**ON, "PROFILE_ENABLED": "true"},
        profile_service=service,
        email_session_service=Sessions(),
    )
    path = "/api/v1/account/deletion"
    assert web.post(path, json=body, headers=AUTH).status_code == 204
    assert [call[0] for call in service.method_calls] == [used]
    for wrong in ({}, {"password": "secret words", "google_id_token": TOKEN}):
        assert web.post(path, json=wrong, headers=AUTH).status_code == 422
    service.delete_account_with_google.side_effect = GoogleAccountMismatchError(TOKEN)
    answer = web.post(path, json={"google_id_token": TOKEN}, headers=AUTH)
    assert (answer.status_code, answer.json()["code"]) == (
        403,
        "google_account_mismatch",
    )


def test_the_contract_hides_what_is_secret():
    schema = client(MagicMock()).get("/openapi.json").json()
    fields = schema["components"]["schemas"]["GoogleSignInRequest"]["properties"]
    assert fields["id_token"]["writeOnly"] is True
    assert "client_secret" not in json.dumps(schema)
