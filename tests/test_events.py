from collections import Counter

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.data_timeline import (
    AFFECTED_CHECKOUTS,
    DUPLICATE_NORMAL,
    DUPLICATE_VICTIMS,
    EXPIRED_VICTIMS,
    HEALED_LATE,
    NORMAL_CHECKOUTS,
    REFUNDED_BY_SUPPORT,
)
from app.db.models import Event, EventStatus, Order, Payment, PaymentStatus
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _h():
    token = client.post(
        "/auth/login", json={"email": "operator@example.com", "password": "Operator12345"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _get(**params):
    r = client.get("/events", params=params, headers=_h())
    assert r.status_code == 200, r.text
    return r.json()


def test_requires_login():
    assert client.get("/events").status_code in (401, 403)


def test_counts_by_status():
    victims = AFFECTED_CHECKOUTS - REFUNDED_BY_SUPPORT - HEALED_LATE
    assert _get(limit=1)["total"] == NORMAL_CHECKOUTS + DUPLICATE_NORMAL + AFFECTED_CHECKOUTS + DUPLICATE_VICTIMS
    assert _get(status="CONSUMED", limit=1)["total"] == NORMAL_CHECKOUTS + DUPLICATE_NORMAL + HEALED_LATE
    assert _get(status="EXPIRED", limit=1)["total"] == EXPIRED_VICTIMS
    assert (
        _get(status="DEAD_LETTERED", limit=1)["total"]
        == REFUNDED_BY_SUPPORT + (victims - EXPIRED_VICTIMS) + DUPLICATE_VICTIMS
    )


def test_replayable_expired_and_schema_shapes():
    parked = _get(status="DEAD_LETTERED", limit=1)["items"][0]
    assert parked["payload"]["cartId"] and "cart_id" not in parked["payload"]
    assert parked["schema_version"] == "2.0" and parked["attempts"] == 3
    assert parked["last_error"] == "missing required field cart_id"
    expired = _get(status="EXPIRED", limit=1)["items"][0]
    assert expired["payload"] is None
    healthy = _get(status="CONSUMED", limit=1)["items"][0]
    assert "cart_id" in healthy["payload"] and healthy["schema_version"] == "1.0"


def test_duplicates_and_missing_events():
    with SessionLocal() as db:
        per_payment = Counter(db.scalars(select(Event.payment_id)))
        no_event = set(db.scalars(select(Payment.payment_id).where(Payment.status.in_(
            [PaymentStatus.FAILED, PaymentStatus.PENDING])))) & set(per_payment)
    assert sum(1 for n in per_payment.values() if n == 2) == DUPLICATE_NORMAL + DUPLICATE_VICTIMS
    assert not no_event  # failed and pending payments never publish an event


def test_events_explain_the_98_victims_and_match_orders():
    with SessionLocal() as db:
        captured = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.CAPTURED)))
        ordered = set(db.scalars(select(Order.payment_id)))
        victims = captured - ordered
        parked = set(db.scalars(select(Event.payment_id).where(
            Event.status == EventStatus.DEAD_LETTERED, Event.payment_id.in_(victims))))
        expired = set(db.scalars(select(Event.payment_id).where(Event.status == EventStatus.EXPIRED)))
        consumed = set(db.scalars(select(Event.payment_id).where(Event.status == EventStatus.CONSUMED)))
    assert len(victims) == 98
    assert len(parked) == 90 and len(expired) == 8 and parked | expired == victims
    assert consumed == ordered  # every consumed event produced exactly the orders that exist


def test_lookup_and_validation():
    first = _get(limit=1)["items"][0]
    assert _get(event_id=first["event_id"])["total"] == 1
    assert _get(cart_id=first["cart_id"])["total"] >= 1
    ts = [e["published_at"] for e in _get(limit=30)["items"]]
    assert ts == sorted(ts)
    assert client.get("/events", params={"status": "LOST"}, headers=_h()).status_code == 422
    assert client.get("/events", params={"limit": 500}, headers=_h()).status_code == 422
