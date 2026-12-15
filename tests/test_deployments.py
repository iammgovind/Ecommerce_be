import uuid

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


ADMIN = lambda: _headers("admin@example.com", "Admin12345")  # noqa: E731
OPERATOR = lambda: _headers("operator@example.com", "Operator12345")  # noqa: E731


def test_requires_login():
    assert client.get("/deployments").status_code in (401, 403)


def test_list_is_newest_first_and_culprit_release_is_present():
    r = client.get("/deployments", headers=OPERATOR())
    assert r.status_code == 200
    items = r.json()
    times = [d["deployed_at"] for d in items]
    assert times == sorted(times, reverse=True)
    culprit = [d for d in items if d["service"] == "checkout" and d["version"] == "v2.14.0"]
    assert culprit and culprit[0]["deployed_at"] == "2026-12-15T09:00:00"
    assert "cart_id" in " ".join(culprit[0]["changes"])


def test_filters():
    h = OPERATOR()
    only_checkout = client.get("/deployments", params={"service": "checkout"}, headers=h).json()
    assert only_checkout and all(d["service"] == "checkout" for d in only_checkout)
    incident_day = client.get("/deployments", params={"from": "2026-12-15T00:00:00"}, headers=h).json()
    assert any(d["version"] == "v2.14.0" for d in incident_day)
    assert all(d["deployed_at"] >= "2026-12-15T00:00:00" for d in incident_day)
    assert client.get("/deployments", params={"from": "not-a-date"}, headers=h).status_code == 422


def test_only_admin_can_create_and_duplicates_rejected():
    body = {
        "service": f"svc-{uuid.uuid4().hex[:6]}",
        "version": "v1.0.0",
        "deployed_by": "release-bot",
        "summary": "Test release",
        "changes": ["a change"],
    }
    assert client.post("/deployments", json=body, headers=OPERATOR()).status_code == 403
    created = client.post("/deployments", json=body, headers=ADMIN())
    assert created.status_code == 201
    assert created.json()["status"] == "SUCCESS" and created.json()["deployed_at"]
    assert client.post("/deployments", json=body, headers=ADMIN()).status_code == 409
