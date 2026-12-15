import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


@pytest.fixture
def creds():
    return {
        "email": f"user-{uuid.uuid4().hex[:8]}@example.com",
        "full_name": "Test User",
        "password": "Passw0rd123",
    }


def _login(creds):
    return client.post("/auth/login", json={"email": creds["email"], "password": creds["password"]})


def test_register_login_me_flow(creds):
    r = client.post("/auth/register", json=creds)
    assert r.status_code == 201
    assert r.json()["role"] == "VIEWER"
    assert "password" not in r.text

    tokens = _login(creds).json()
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert me.status_code == 200
    assert me.json()["email"] == creds["email"]


def test_duplicate_and_weak_password(creds):
    assert client.post("/auth/register", json=creds).status_code == 201
    assert client.post("/auth/register", json=creds).status_code == 409
    weak = {**creds, "email": "weak@example.com", "password": "alllettersonly"}
    assert client.post("/auth/register", json=weak).status_code == 422


def test_bad_login_and_missing_or_invalid_token(creds):
    client.post("/auth/register", json=creds)
    assert client.post("/auth/login", json={"email": creds["email"], "password": "wrongpass1"}).status_code == 401
    assert client.get("/auth/me").status_code in (401, 403)
    assert client.get("/auth/me", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_logout_invalidates_token(creds):
    client.post("/auth/register", json=creds)
    headers = {"Authorization": f"Bearer {_login(creds).json()['access_token']}"}
    assert client.get("/auth/me", headers=headers).status_code == 200
    assert client.post("/auth/logout", headers=headers).status_code == 204
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.post("/auth/logout", headers=headers).status_code == 401
    # A new login still works
    assert _login(creds).status_code == 200


def test_admin_can_promote_user_and_effect_is_immediate(creds):
    user_id = client.post("/auth/register", json=creds).json()["id"]
    user_h = {"Authorization": f"Bearer {_login(creds).json()['access_token']}"}
    admin = client.post("/auth/login", json={"email": "admin@example.com", "password": "Admin12345"}).json()
    admin_h = {"Authorization": f"Bearer {admin['access_token']}"}

    assert client.get("/auth/users", headers=user_h).status_code == 403
    assert client.patch(f"/auth/users/{user_id}/role", json={"role": "OPERATOR"}, headers=user_h).status_code == 403

    r = client.patch(f"/auth/users/{user_id}/role", json={"role": "OPERATOR"}, headers=admin_h)
    assert r.status_code == 200 and r.json()["role"] == "OPERATOR"
    # Role is read from the database on each request, so the old token reflects it at once
    assert client.get("/auth/me", headers=user_h).json()["role"] == "OPERATOR"
    assert any(u["id"] == user_id for u in client.get("/auth/users", headers=admin_h).json())


def test_role_change_edge_cases():
    admin = client.post("/auth/login", json={"email": "admin@example.com", "password": "Admin12345"}).json()
    h = {"Authorization": f"Bearer {admin['access_token']}"}
    assert client.patch("/auth/users/999999/role", json={"role": "VIEWER"}, headers=h).status_code == 404
    assert client.patch(f"/auth/users/{admin['user']['id']}/role", json={"role": "VIEWER"}, headers=h).status_code == 409
    assert client.patch("/auth/users/1/role", json={"role": "SUPERUSER"}, headers=h).status_code == 422


def test_token_is_valid_for_24_hours(creds):
    client.post("/auth/register", json=creds)
    body = _login(creds).json()
    assert body["expires_in"] == 24 * 3600
    assert "refresh_token" not in body
    assert client.post("/auth/refresh", json={"refresh_token": "x"}).status_code == 404


def test_swagger_has_bearer_security():
    spec = client.get("/openapi.json").json()
    schemes = spec["components"]["securitySchemes"]
    assert any(s.get("scheme") == "bearer" and s.get("bearerFormat") == "JWT" for s in schemes.values())
