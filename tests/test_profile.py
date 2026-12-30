"""Profile: the HTTP contract, the off switch, privacy and the goodbye email."""

from datetime import UTC, datetime
import json
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.application.email_delivery import (
    AuthenticationEmailDispatcher,
    DeliveryReceipt,
    EmailDeliveryError,
)
from app.application.session_lifecycle import AccessTokenInvalidError
from app.config import load_settings
from app.domain.authentication import (
    AuthenticationEmailOutboxRecord,
    OutboxMessageKind,
    OutboxStatus,
)
from app.domain.profile import (
    DeletionSummary,
    NewPasswordRejectedError,
    PasswordIncorrectError,
    PasswordTriesExceededError,
    Profile,
    ProfileUnavailableError,
    ProfileValidationError,
    ShownWeight,
    clean_name,
)
from app.infrastructure.authentication.email_delivery import (
    AuthenticationEmailTemplateRenderer,
)
from app.infrastructure.authentication.registration import AesGcmOutboxCipher
from app.infrastructure.relational import RELATIONAL_METADATA
from app.main import create_app

AUTH = {"Authorization": "Bearer valid-token", "X-Request-ID": "profile-test"}
PATH = "/api/v1/account"
NOW = datetime(2027, 1, 18, 14, tzinfo=UTC)
SECRET = "my very secret password"
ROUTES = [
    ("get", "/profile", None),
    ("patch", "/profile", {"display_name": "Sam"}),
    ("get", "/deletion-summary", None),
    (
        "post",
        "/password",
        {"current_password": SECRET, "new_password": "another long password"},
    ),
    ("post", "/deletion", {"password": SECRET}),
]


class Sessions:
    account_id, session_id = uuid4(), uuid4()

    def authenticate(self, token, request_id):
        if token != "valid-token":
            raise AccessTokenInvalidError("invalid")
        return SimpleNamespace(
            account_id=self.account_id, session_id=self.session_id
        ), None


def client(service=None, enabled="true"):
    app = create_app(
        load_settings({"PROFILE_ENABLED": enabled}),
        email_session_service=Sessions(),
        profile_service=service or MagicMock(),
    )
    return TestClient(app, raise_server_exceptions=False)


def call(web, method, path, body=None, headers=AUTH):
    return web.request(method.upper(), PATH + path, json=body, headers=headers)


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_off_by_default_and_strangers_learn_nothing(method, path, body):
    assert load_settings({}).profile_enabled is False
    off = client(enabled="false")
    assert call(off, method, path, body).json()["code"] == "profile_not_enabled"
    for web in (off, client()):
        assert call(web, method, path, body, {}).status_code == 401
        wrong = {"Authorization": "Bearer other"}
        assert call(web, method, path, body, wrong).status_code == 401


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_without_its_parts_the_server_says_so(method, path, body):
    app = create_app(
        load_settings({"PROFILE_ENABLED": "true"}), email_session_service=Sessions()
    )
    response = call(TestClient(app), method, path, body)
    assert (response.status_code, response.json()["code"]) == (
        503,
        "dependency_unavailable",
    )


def test_reading_and_changing():
    service = MagicMock()
    service.read.return_value = Profile("Sam Taylor", "sam@example.com", None)
    service.change.return_value = Profile(
        "Sam", "sam@example.com", ShownWeight.POUNDS
    )
    web = client(service)
    first = call(web, "get", "/profile")
    assert first.json() == {
        "display_name": "Sam Taylor",
        "email": "sam@example.com",
        "weight_unit": None,
        "has_password": True,
        "google_connected": False,
    }
    assert first.headers["cache-control"] == "no-store"
    changed = call(web, "patch", "/profile", {"weight_unit": "lb"})
    assert changed.json()["weight_unit"] == "lb"
    person = service.change.call_args.args[0]
    assert (person.account_id, person.session_id) == (
        Sessions.account_id,
        Sessions.session_id,
    )
    assert service.change.call_args.kwargs == {
        "display_name": None,
        "weight_unit": ShownWeight.POUNDS,
    }


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"display_name": ""},
        {"display_name": "x" * 161},
        {"display_name": 5},
        {"weight_unit": "stone"},
        {"email": "new@example.com"},
        {"display_name": "Sam", "currency": "EUR"},
    ],
)
def test_only_known_fields_can_change(body):
    service = MagicMock()
    assert call(client(service), "patch", "/profile", body).status_code == 422
    service.change.assert_not_called()


def test_the_summary_is_only_numbers():
    service = MagicMock()
    service.deletion_summary.return_value = DeletionSummary(214, 38, 61, 540, 12, 1, 9)
    assert call(client(service), "get", "/deletion-summary").json() == {
        "tasks": 214,
        "workouts": 38,
        "water_days": 61,
        "focus_minutes": 540,
        "reviews": 12,
        "programs": 1,
        "food_days": 9,
    }


@pytest.mark.parametrize("route", ROUTES[3:])
def test_a_wrong_password_is_not_a_lost_session(route):
    service = MagicMock()
    action = service.change_password if route[1] == "/password" else service.delete_account
    action.side_effect = PasswordIncorrectError(4)
    wrong = call(client(service), *route)
    assert (wrong.status_code, wrong.json()["code"]) == (403, "password_incorrect")
    assert wrong.json()["tries_left"] == 4
    assert wrong.headers["x-request-id"] == "profile-test"
    assert int(wrong.headers["content-length"]) == len(wrong.content)
    action.side_effect = PasswordTriesExceededError(900)
    locked = call(client(service), *route)
    assert (locked.status_code, locked.headers["retry-after"]) == (429, "900")
    assert locked.json()["code"] == "password_tries_exceeded"
    action.side_effect = None
    assert call(client(service), *route).status_code == 204


def test_other_failures_are_safe():
    service = MagicMock()
    service.change_password.side_effect = NewPasswordRejectedError(SECRET)
    service.read.side_effect = ProfileUnavailableError(SECRET)
    service.change.side_effect = ProfileValidationError(SECRET)
    service.delete_account.side_effect = RuntimeError(SECRET)
    web = client(service)
    answers = [
        call(web, *ROUTES[3]),
        call(web, *ROUTES[0]),
        call(web, *ROUTES[1]),
        call(web, *ROUTES[4]),
    ]
    assert [(a.status_code, a.json()["code"]) for a in answers] == [
        (400, "password_rejected"),
        (503, "dependency_unavailable"),
        (422, "request_validation_failed"),
        (500, "internal_server_error"),
    ]
    assert all(SECRET not in a.text for a in answers)


def test_refused_input_never_comes_back(caplog):
    with caplog.at_level(logging.DEBUG):
        for path, body in (
            ("/password", {"current_password": SECRET, "new_password": "short one"}),
            ("/deletion", {"password": SECRET, "reason": "private words"}),
            ("/deletion", {"password": "x" * 1025}),
        ):
            answer = call(client(), "post", path, body)
            assert (answer.status_code, answer.json()["details"]) == (422, [])
            assert SECRET not in answer.text and "private" not in answer.text
    assert SECRET not in caplog.text


def test_names_follow_the_sign_up_rule():
    assert clean_name("  Sam Taylor ") == "Sam Taylor"
    for wrong in ("", "   ", "x" * 161):
        with pytest.raises(ProfileValidationError):
            clean_name(wrong)
    assert "Sam" not in repr(Profile("Sam", "sam@example.com", None))


def test_the_contract_is_documented():
    schema = create_app(load_settings({})).openapi()
    assert schema["x-pos-profile-contract-version"] == "1.0"
    for path in ("/password", "/deletion"):
        responses = schema["paths"][PATH + path]["post"]["responses"]
        assert {"204", "401", "403", "429"} <= set(responses)
        assert "Retry-After" in responses["429"]["headers"]
    secret = schema["components"]["schemas"]["DeleteAccountRequest"]["properties"]
    assert secret["password"]["writeOnly"] is True


def test_everything_that_belongs_to_an_account_goes_with_it():
    """A new table without CASCADE would leave data behind or block deleting."""
    kept_without_owner = {"security_events", "authentication_email_outbox"}
    for table in RELATIONAL_METADATA.tables.values():
        for key in table.foreign_keys:
            if key.column.table.name == "user_accounts":
                wanted = "SET NULL" if table.name in kept_without_owner else "CASCADE"
                assert key.ondelete == wanted, table.name


def goodbye():
    cipher = AesGcmOutboxCipher(b"e" * 32, key_id="test", key_version=1)
    record_id = uuid4()
    context = f"account-deleted:{record_id}"
    sealed = cipher.encrypt_account_deleted(context=context.encode())
    return cipher, AuthenticationEmailOutboxRecord(
        id=record_id,
        message_kind=OutboxMessageKind.ACCOUNT_DELETED,
        recipient_normalized_email="sam@example.com",
        payload_ciphertext=sealed.ciphertext,
        encryption_key_id=sealed.key_id,
        encryption_key_version=sealed.key_version,
        deduplication_key=context,
        status=OutboxStatus.PENDING,
        created_at=NOW,
        available_at=NOW,
    )


@pytest.mark.parametrize(
    ("error", "removed"),
    [
        (None, True),
        (EmailDeliveryError("provider_rejected", retryable=False), True),
        (EmailDeliveryError("provider_unavailable", retryable=True), False),
    ],
)
def test_the_address_goes_once_the_goodbye_is_sent(error, removed):
    cipher, record = goodbye()
    unit, provider = MagicMock(), MagicMock()
    unit.__enter__.return_value = unit
    unit.__exit__.return_value = None
    unit.email_outbox.claim_available.return_value = [record]
    provider.send.side_effect = error
    provider.send.return_value = DeliveryReceipt("provider-id")
    AuthenticationEmailDispatcher(
        lambda _: unit,
        AuthenticationEmailTemplateRenderer(cipher, "POS <auth@example.com>"),
        provider,
    ).process_pending(5)
    message = provider.send.call_args.args[0]
    assert message.recipient == "sam@example.com"
    assert "deleted" in message.subject and "30 days" in message.text
    assert unit.email_outbox.remove.called is removed


def test_other_emails_stay_in_the_outbox():
    record = goodbye()[1]
    object.__setattr__(record, "message_kind", OutboxMessageKind.PASSWORD_RESET)
    unit, renderer = MagicMock(), MagicMock()
    unit.__enter__.return_value = unit
    unit.__exit__.return_value = None
    unit.email_outbox.claim_available.return_value = [record]
    AuthenticationEmailDispatcher(lambda _: unit, renderer, MagicMock()).process_pending(1)
    unit.email_outbox.remove.assert_not_called()


def test_the_json_error_is_one_flat_envelope():
    service = MagicMock()
    service.delete_account.side_effect = PasswordIncorrectError(1)
    body = json.loads(call(client(service), *ROUTES[4]).content)
    assert set(body) == {"code", "message", "request_id", "details", "tries_left"}
