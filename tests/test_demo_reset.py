from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import reset as reset_module
from app.db.models import Order, Payment, PaymentStatus
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _admin():
    return _headers("admin@example.com", "Admin12345")


def _operator():
    return _headers("operator@example.com", "Operator12345")


def test_only_admin_and_confirm_required():
    assert client.post("/demo/reset", json={"confirm": True}).status_code in (401, 403)
    assert client.post("/demo/reset", json={"confirm": True}, headers=_operator()).status_code == 403
    assert client.post("/demo/reset", json={}, headers=_admin()).status_code == 422
    assert client.post("/demo/reset", json={"confirm": False}, headers=_admin()).status_code == 422


def test_reset_restores_the_incident_and_keeps_users():
    admin = _admin()
    client.post(
        "/deployments",
        json={"service": "reset-test", "version": "v9.9.9", "deployed_by": "tester", "summary": "temp"},
        headers=admin,
    )
    # Simulate a finished recovery: one victim now has an order.
    with SessionLocal() as db:
        captured = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.CAPTURED)))
        victim = sorted(captured - set(db.scalars(select(Order.payment_id))))[0]
        db.add(Order(order_id="ORD-FAKE", payment_id=victim, cart_id="C", customer_email="x@example.com",
                     total_amount=1, source="AGENT_RECOVERY", created_at="2026-12-15T11:00:00"))
        db.commit()

    r = client.post("/demo/reset", json={"confirm": True}, headers=admin)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["seeded"]["payments"] == 880 and body["seeded"]["orders"] == 712 and body["seeded"]["events"] == 830
    assert body["kept"] == ["users", "revoked_tokens", "lessons"]

    versions = [d["version"] for d in client.get("/deployments", headers=admin).json()]
    assert "v9.9.9" not in versions and "v2.14.0" in versions
    with SessionLocal() as db:
        captured = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.CAPTURED)))
        assert len(captured - set(db.scalars(select(Order.payment_id)))) == 98
    # Same token still works: users and logins were kept
    assert client.get("/auth/me", headers=admin).status_code == 200


def test_concurrent_reset_is_blocked():
    assert reset_module._lock.acquire(blocking=False)
    try:
        assert client.post("/demo/reset", json={"confirm": True}, headers=_admin()).status_code == 409
    finally:
        reset_module._lock.release()
