"""AUTH-M1: every /api/v1 response, success or error, is marked no-store."""

import re
from uuid import uuid4

from tests.test_notifications_api import client_fixture

AUTH = {"Authorization": "Bearer valid-token", "X-Request-ID": "no-store-test"}
PAYLOAD = {
    "title": "Synthetic item",
    "scheduled_for_date": "2026-09-23",
    "timezone": "America/New_York",
    "is_priority": False,
}
METHODS = ("get", "post", "put", "patch", "delete")


def assert_private(response):
    assert response.headers.get_list("cache-control") == ["no-store"], response.request.url
    assert response.headers.get_list("pragma") == ["no-cache"], response.request.url


def api_operations(client):
    schema = client.get("/openapi.json").json()
    for path, item in schema["paths"].items():
        if not path.startswith("/api/v1/"):
            continue
        for method in METHODS:
            if method in item:
                yield method, re.sub(r"\{[^}]+\}", str(uuid4()), path)


def test_every_api_route_is_no_store_without_credentials():
    client, *_ = client_fixture()
    seen = list(api_operations(client))
    assert len(seen) >= 27  # the whole /api/v1 surface, not a sample
    for method, path in seen:
        response = client.request(method, path, json={} if method != "get" else None)
        assert_private(response)


def test_every_api_route_is_no_store_with_a_rejected_credential():
    client, *_ = client_fixture()
    headers = {"Authorization": "Bearer wrong-token", "Idempotency-Key": "k1"}
    for method, path in api_operations(client):
        response = client.request(method, path, headers=headers, json={} if method != "get" else None)
        assert_private(response)


def test_authenticated_success_and_error_responses_are_no_store():
    client, *_ = client_fixture()
    created = client.post(
        "/api/v1/plan/items", headers={**AUTH, "Idempotency-Key": "ns-1"}, json=PAYLOAD
    )
    assert created.status_code == 201
    item = created.json()["id"]
    calls = [
        ("get", "/api/v1/today?timezone=UTC", None),
        ("get", "/api/v1/plan?selected_date=2026-09-23&timezone=UTC", None),
        ("get", f"/api/v1/plan/items/{item}", None),
        ("patch", f"/api/v1/plan/items/{item}", {"expected_version": 1, "title": "Edited"}),
        ("post", f"/api/v1/plan/items/{item}/complete", {"expected_version": 2}),
        ("get", "/api/v1/features", None),
        ("get", "/api/v1/onboarding", None),
        ("put", "/api/v1/account/timezone", {"timezone": "America/New_York"}),
        ("get", "/api/v1/notifications?timezone=America/New_York", None),
        ("get", "/api/v1/notifications/unread-count", None),
        ("post", "/api/v1/notifications/read-all", {}),
        # errors
        ("get", f"/api/v1/plan/items/{uuid4()}", None),
        ("get", "/api/v1/today?timezone=Nowhere/Land", None),
        ("post", "/api/v1/plan/items", {"title": ""}),
    ]
    for method, path, body in calls:
        headers = {**AUTH, "Idempotency-Key": "ns-2"} if path == "/api/v1/plan/items" else AUTH
        response = client.request(method, path, headers=headers, json=body)
        assert_private(response)


def test_the_headers_are_replaced_not_duplicated_on_routes_that_already_set_them():
    client, *_ = client_fixture()
    for path in ("/api/v1/today?timezone=UTC", "/api/v1/features", "/api/v1/auth/session"):
        assert_private(client.get(path, headers=AUTH))


def test_non_api_routes_are_left_alone():
    client, *_ = client_fixture()
    response = client.get("/health")
    assert response.status_code == 200
    assert "cache-control" not in response.headers
