from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.models import Payment, PaymentStatus
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _h():
    token = client.post(
        "/auth/login", json={"email": "operator@example.com", "password": "Operator12345"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _call(arguments):
    return client.post("/tools/call", json={"tool": "get_payments", "arguments": arguments}, headers=_h())


def _db_total(*filters):
    with SessionLocal() as db:
        return db.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(*filters))


def test_tool_is_listed_with_a_useful_description():
    tool = next(t for t in client.get("/tools", headers=_h()).json() if t["name"] == "get_payments")
    assert tool["kind"] == "read" and "INR" in tool["description"]
    assert {"status", "from", "to", "payment_id", "cart_id", "limit"} <= set(tool["input_schema"]["properties"])


def test_tool_matches_the_rest_api_exactly():
    args = {"status": "CAPTURED", "from": "2026-12-15T09:15:00", "to": "2026-12-15T10:00:00", "limit": 2}
    tool = _call(args)
    assert tool.status_code == 200, tool.text
    rest = client.get("/payments", params=args, headers=_h()).json()
    assert tool.json()["result"] == rest
    assert rest["items"][0]["amount"].count(".") == 1  # money stays an exact string, never a float


def test_total_amount_covers_all_matches_not_just_the_page():
    window = {"status": "CAPTURED", "from": "2026-12-15T09:15:00", "to": "2026-12-15T10:00:00"}
    one = _call({**window, "limit": 1}).json()["result"]
    many = _call({**window, "limit": 200}).json()["result"]
    assert one["total"] == many["total"] == 110
    assert one["total_amount"] == many["total_amount"]
    expected = _db_total(
        Payment.status == PaymentStatus.CAPTURED,
        Payment.created_at >= "2026-12-15T09:15:00",
        Payment.created_at <= "2026-12-15T10:00:00",
    )
    assert Decimal(one["total_amount"]) == Decimal(expected) and one["currency"] == "INR"


def test_everything_and_nothing():
    everything = client.get("/payments", params={"limit": 1}, headers=_h()).json()
    assert everything["total"] == 880 and Decimal(everything["total_amount"]) == Decimal(_db_total())
    nothing = _call({"payment_id": "PAY-NOPE"}).json()["result"]
    assert nothing["total"] == 0 and Decimal(nothing["total_amount"]) == 0 and nothing["items"] == []


def test_bad_input_is_explained_and_summary_is_logged():
    bad = _call({"status": "PAID", "limit": 999})
    assert bad.status_code == 422
    text = " ".join(bad.json()["detail"]["errors"])
    assert "status" in text and "limit" in text
    ok = _call({"status": "FAILED", "limit": 1}).json()
    latest = client.get("/tool-calls", params={"tool": "get_payments"}, headers=_h()).json()["items"][0]
    assert latest["id"] == ok["call_id"] and latest["result_summary"].startswith("45 payments, INR ")
