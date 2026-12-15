from fastapi.testclient import TestClient

from app.data_timeline import AFFECTED_CHECKOUTS, NORMAL_CHECKOUTS, REFUNDED_BY_SUPPORT
from app.db.seed_payments import FAILED_ATTEMPTS, PENDING_ATTEMPTS
from app.main import app

client = TestClient(app)


def _h():
    token = client.post(
        "/auth/login", json={"email": "operator@example.com", "password": "Operator12345"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _get(**params):
    r = client.get("/payments", params=params, headers=_h())
    assert r.status_code == 200, r.text
    return r.json()


def test_requires_login():
    assert client.get("/payments").status_code in (401, 403)


def test_counts_by_status():
    assert _get(limit=1)["total"] == NORMAL_CHECKOUTS + AFFECTED_CHECKOUTS + FAILED_ATTEMPTS + PENDING_ATTEMPTS
    assert _get(status="REFUNDED", limit=1)["total"] == REFUNDED_BY_SUPPORT
    assert _get(status="FAILED", limit=1)["total"] == FAILED_ATTEMPTS
    assert _get(status="PENDING", limit=1)["total"] == PENDING_ATTEMPTS
    assert _get(status="CAPTURED", limit=1)["total"] == NORMAL_CHECKOUTS + AFFECTED_CHECKOUTS - REFUNDED_BY_SUPPORT


def test_inr_amounts_and_shape():
    items = _get(limit=200)["items"]
    assert all(p["currency"] == "INR" for p in items)
    assert all(300 <= float(p["amount"]) <= 15200 for p in items)
    refunded = _get(status="REFUNDED")["items"]
    assert all(p["refunded_at"] for p in refunded)
    assert all(p["refunded_at"] is None for p in _get(status="CAPTURED", limit=50)["items"])


def test_ids_match_the_logs():
    failing = client.get(
        "/logs", params={"service": "order-service", "level": "ERROR", "limit": 1}, headers=_h()
    ).json()["items"][0]
    payment = _get(payment_id=failing["payment_id"])["items"][0]
    assert payment["created_at"] >= "2026-12-15T09:15:00"
    assert payment["status"] in ("CAPTURED", "REFUNDED")
    assert _get(cart_id=payment["cart_id"])["total"] == 1


def test_window_paging_and_validation():
    incident = _get(**{"from": "2026-12-15T09:15:00"})
    assert incident["total"] >= AFFECTED_CHECKOUTS
    ts = [p["created_at"] for p in _get(limit=20)["items"]]
    assert ts == sorted(ts)
    assert client.get("/payments", params={"status": "PAID"}, headers=_h()).status_code == 422
    assert client.get("/payments", params={"limit": 500}, headers=_h()).status_code == 422
