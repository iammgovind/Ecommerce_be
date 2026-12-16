from fastapi.testclient import TestClient
from sqlalchemy import select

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
    return client.post("/tools/call", json={"tool": "get_events", "arguments": arguments}, headers=_h())


def _victim_ids():
    with SessionLocal() as db:
        captured = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.CAPTURED)))
        return sorted(captured - set(db.scalars(select(Order.payment_id))))


def test_tool_is_listed_and_explains_replay_vs_refund():
    tool = next(t for t in client.get("/tools", headers=_h()).json() if t["name"] == "get_events")
    assert tool["kind"] == "read" and "replay" in tool["description"] and "refund" in tool["description"]
    assert "payment_ids" in tool["input_schema"]["properties"]


def test_tool_matches_the_rest_api_exactly():
    ids = _victim_ids()[:25]
    tool = _call({"payment_ids": ids, "limit": 5}).json()["result"]
    rest = client.get("/events", params={"payment_ids": ",".join(ids), "limit": 5}, headers=_h()).json()
    assert tool == rest
    assert _call({"status": "EXPIRED", "limit": 3}).json()["result"] == client.get(
        "/events", params={"status": "EXPIRED", "limit": 3}, headers=_h()).json()


def test_status_counts_decide_replay_vs_refund_for_the_98_victims():
    victims = _victim_ids()
    assert len(victims) == 98
    r = _call({"payment_ids": victims, "limit": 1}).json()["result"]
    assert r["status_counts"] == {"CONSUMED": 0, "DEAD_LETTERED": 96, "EXPIRED": 8}
    assert r["total"] == 104 and len(r["items"]) == 1   # counts cover every match, not just the page

    expired = _call({"payment_ids": victims, "status": "EXPIRED", "limit": 200}).json()["result"]
    assert {e["payment_id"] for e in expired["items"]}.isdisjoint(
        {e["payment_id"] for e in _call({"payment_ids": victims, "status": "DEAD_LETTERED", "limit": 200}).json()["result"]["items"]})
    assert all(e["payload"] is None for e in expired["items"])


def test_duplicates_and_filters_keep_the_counts_consistent():
    parked = _call({"payment_ids": _victim_ids(), "status": "DEAD_LETTERED", "limit": 200}).json()["result"]
    per_payment = {}
    for e in parked["items"]:
        per_payment[e["payment_id"]] = per_payment.get(e["payment_id"], 0) + 1
    assert len(per_payment) == 90 and sum(1 for n in per_payment.values() if n == 2) == 6
    assert parked["status_counts"] == {"CONSUMED": 0, "DEAD_LETTERED": 96, "EXPIRED": 0}

    everything = _call({"limit": 1}).json()["result"]
    assert everything["total"] == 830 == sum(everything["status_counts"].values())
    empty = _call({"payment_ids": []}).json()["result"]
    assert empty["total"] == 0 and empty["items"] == [] and sum(empty["status_counts"].values()) == 0


def test_limits_bad_input_and_history_line():
    too_many = [f"PAY-{n}" for n in range(201)]
    bad = _call({"payment_ids": too_many, "status": "LOST"})
    assert bad.status_code == 422
    text = " ".join(bad.json()["detail"]["errors"])
    assert "payment_ids" in text and "status" in text
    assert client.get("/events", params={"payment_ids": ",".join(too_many)}, headers=_h()).status_code == 422

    ok = _call({"payment_ids": _victim_ids(), "limit": 1}).json()
    latest = client.get("/tool-calls", params={"tool": "get_events"}, headers=_h()).json()["items"][0]
    assert latest["id"] == ok["call_id"]
    assert latest["result_summary"] == "104 events: 96 DEAD_LETTERED, 8 EXPIRED"
