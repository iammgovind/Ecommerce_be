from fastapi.testclient import TestClient
from sqlalchemy import select

from app.data_timeline import AFFECTED_CHECKOUTS, HEALED_LATE, NORMAL_CHECKOUTS, REFUNDED_BY_SUPPORT
from app.db.models import Order, Payment, PaymentStatus
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _h():
    token = client.post(
        "/auth/login", json={"email": "operator@example.com", "password": "Operator12345"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _get(**params):
    r = client.get("/orders", params=params, headers=_h())
    assert r.status_code == 200, r.text
    return r.json()


def test_requires_login():
    assert client.get("/orders").status_code in (401, 403)


def test_counts_by_source():
    assert _get(limit=1)["total"] == NORMAL_CHECKOUTS + HEALED_LATE
    assert _get(source="EVENT", limit=1)["total"] == NORMAL_CHECKOUTS
    assert _get(source="RETRY_JOB", limit=1)["total"] == HEALED_LATE
    assert _get(source="AGENT_RECOVERY", limit=1)["total"] == 0


def test_late_orders_are_numbered_after_timeline_and_created_late():
    late = _get(source="RETRY_JOB")["items"]
    ids = [o["order_id"] for o in late]
    assert ids[0] == "ORD-700821" and ids == sorted(ids)
    created = [o["created_at"] for o in late]
    assert created == sorted(created)
    for o in late:
        payment = client.get("/payments", params={"payment_id": o["payment_id"]}, headers=_h()).json()["items"][0]
        assert payment["status"] == "CAPTURED"
        assert payment["created_at"] >= "2026-12-15T09:15:00"
        assert o["created_at"] > payment["created_at"]
        assert o["total_amount"] == payment["amount"] and o["customer_email"] == payment["customer_email"]


def test_reconciliation_answer_key_is_98_victims():
    with SessionLocal() as db:
        captured = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.CAPTURED)))
        ordered = set(db.scalars(select(Order.payment_id)))
        refunded = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.REFUNDED)))
    victims = captured - ordered
    assert len(victims) == AFFECTED_CHECKOUTS - REFUNDED_BY_SUPPORT - HEALED_LATE == 98
    assert all(v < "PAY-200000" for v in victims)
    assert refunded.isdisjoint(ordered)


def test_lookup_and_validation():
    first = _get(limit=1)["items"][0]
    assert _get(payment_id=first["payment_id"])["items"][0]["order_id"] == first["order_id"]
    assert _get(cart_id=first["cart_id"])["total"] == 1
    assert client.get("/orders", params={"source": "MAGIC"}, headers=_h()).status_code == 422
    assert client.get("/orders", params={"limit": 500}, headers=_h()).status_code == 422
