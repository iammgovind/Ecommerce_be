from fastapi.testclient import TestClient

from app.data_timeline import AFFECTED_CHECKOUTS
from app.main import app

client = TestClient(app)


def _h():
    token = client.post(
        "/auth/login", json={"email": "operator@example.com", "password": "Operator12345"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _get(**params):
    r = client.get("/logs", params=params, headers=_h())
    assert r.status_code == 200, r.text
    return r.json()


def test_requires_login():
    assert client.get("/logs").status_code in (401, 403)


def test_volume_and_paging():
    page = _get(limit=5)
    assert 4500 <= page["total"] <= 5500
    assert len(page["items"]) == 5 and page["offset"] == 0
    ts = [i["timestamp"] for i in page["items"]]
    assert ts == sorted(ts)
    assert _get(limit=5, offset=5)["items"][0]["id"] != page["items"][0]["id"]


def test_order_errors_start_at_the_failure_time_after_the_release():
    errors = _get(service="order-service", level="ERROR", limit=200)
    assert errors["total"] == AFFECTED_CHECKOUTS
    assert all("cart_id" in i["message"] for i in errors["items"])
    assert errors["items"][0]["timestamp"] >= "2026-12-15T09:15:00"
    before_release = _get(service="order-service", level="ERROR", to="2026-12-15T09:14:59")
    assert before_release["total"] == 0


def test_traps_exist():
    assert _get(q="Slow query", level="WARN")["total"] > 0
    assert _get(service="email-service", level="ERROR", to="2026-12-15T09:00:00")["total"] > 0
    assert _get(q="Deploying v2.14.0")["items"][0]["timestamp"].startswith("2026-12-15T09:00")


def test_payment_trail_and_validation():
    trail = _get(payment_id=_get(level="ERROR", service="order-service", limit=1)["items"][0]["payment_id"])
    assert {i["service"] for i in trail["items"]} == {"checkout", "payment-gateway", "event-bus", "order-service"}
    assert client.get("/logs", params={"level": "LOUD"}, headers=_h()).status_code == 422
    assert client.get("/logs", params={"limit": 500}, headers=_h()).status_code == 422
