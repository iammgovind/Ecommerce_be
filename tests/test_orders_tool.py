from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.models import Order, Payment, PaymentStatus
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _h():
    token = client.post(
        "/auth/login", json={"email": "operator@example.com", "password": "Operator12345"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _call(arguments):
    return client.post("/tools/call", json={"tool": "get_orders", "arguments": arguments}, headers=_h())


def _incident_payment_ids():
    with SessionLocal() as db:
        return list(db.scalars(
            select(Payment.payment_id)
            .where(Payment.status == PaymentStatus.CAPTURED, Payment.created_at >= "2026-12-15T09:15:00",
                   Payment.created_at <= "2026-12-15T10:00:00")
            .order_by(Payment.created_at)
        ))


def test_tool_is_listed_and_describes_the_batch_lookup():
    tool = next(t for t in client.get("/tools", headers=_h()).json() if t["name"] == "get_orders")
    assert tool["kind"] == "read" and "batch" in tool["description"]
    assert "payment_ids" in tool["input_schema"]["properties"]


def test_tool_matches_the_rest_api_exactly():
    r = _call({"source": "RETRY_JOB", "limit": 3})
    assert r.status_code == 200, r.text
    assert r.json()["result"] == client.get("/orders", params={"source": "RETRY_JOB", "limit": 3}, headers=_h()).json()
    ids = _incident_payment_ids()[:20]
    tool = _call({"payment_ids": ids}).json()["result"]
    rest = client.get("/orders", params={"payment_ids": ",".join(ids)}, headers=_h()).json()
    assert tool == rest


def test_batch_lookup_finds_the_payments_with_no_order():
    ids = _incident_payment_ids()
    assert len(ids) == 110
    found = set()
    for start in range(0, len(ids), 200):
        result = _call({"payment_ids": ids[start:start + 200], "limit": 200}).json()["result"]
        found |= {o["payment_id"] for o in result["items"]}
    assert len(found) == 12                      # healed by the retry job
    assert len(set(ids) - found) == 98           # the real victims: charged, no order


def test_total_amount_covers_all_matches_and_empty_batch_is_empty():
    one = _call({"source": "EVENT", "limit": 1}).json()["result"]
    many = _call({"source": "EVENT", "limit": 200}).json()["result"]
    assert one["total"] == many["total"] == 700 and one["total_amount"] == many["total_amount"]
    with SessionLocal() as db:
        expected = db.scalar(select(func.sum(Order.total_amount)).where(Order.source == "EVENT"))
    assert Decimal(one["total_amount"]) == Decimal(expected) and one["currency"] == "INR"

    empty = _call({"payment_ids": []}).json()["result"]
    assert empty["total"] == 0 and Decimal(empty["total_amount"]) == 0 and empty["items"] == []


def test_limits_and_bad_input():
    too_many = [f"PAY-{n}" for n in range(201)]
    bad = _call({"payment_ids": too_many, "source": "MAGIC"})
    assert bad.status_code == 422
    text = " ".join(bad.json()["detail"]["errors"])
    assert "payment_ids" in text and "source" in text
    assert client.get("/orders", params={"payment_ids": ",".join(too_many)}, headers=_h()).status_code == 422
    ok = _call({"source": "RETRY_JOB", "limit": 1}).json()
    latest = client.get("/tool-calls", params={"tool": "get_orders"}, headers=_h()).json()["items"][0]
    assert latest["id"] == ok["call_id"] and latest["result_summary"].startswith("12 orders, INR ")
