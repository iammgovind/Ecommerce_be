import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Event, EventStatus, Order, Payment, PaymentStatus
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _op():
    return _headers("operator@example.com", "Operator12345")


def _reset():
    r = client.post("/demo/reset", json={"confirm": True}, headers=_headers("admin@example.com", "Admin12345"))
    assert r.status_code == 200


@pytest.fixture(scope="module", autouse=True)
def pristine_data():
    _reset()
    yield
    _reset()


def _replay(event_id, **extra):
    return client.post("/tools/call", json={"tool": "replay_event", "arguments": {"event_id": event_id, **extra}}, headers=_op())


FIX = {"transform": "cartId_to_cart_id", "dry_run": False}


def _orders_total():
    return client.get("/orders", params={"limit": 1}, headers=_op()).json()["total"]


def _scenario():
    """Finds the interesting events straight from the database."""
    with SessionLocal() as db:
        captured = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.CAPTURED)))
        victims = captured - set(db.scalars(select(Order.payment_id)))
        parked = list(db.scalars(select(Event).where(
            Event.payment_id.in_(victims), Event.status == EventStatus.DEAD_LETTERED).order_by(Event.event_id)))
        per_payment = {}
        for e in parked:
            per_payment.setdefault(e.payment_id, []).append(e.event_id)
        refunded = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.REFUNDED)))
        return dict(
            single=[v[0] for v in per_payment.values() if len(v) == 1],
            dup=[v for v in per_payment.values() if len(v) == 2],
            expired=db.scalar(select(Event.event_id).where(Event.status == EventStatus.EXPIRED)),
            consumed=db.scalar(select(Event.event_id).where(Event.status == EventStatus.CONSUMED)),
            refunded=db.scalar(select(Event.event_id).where(
                Event.payment_id.in_(refunded), Event.status == EventStatus.DEAD_LETTERED)),
        )


S = None


def _s():
    global S
    S = S or _scenario()
    return S


def test_it_is_a_write_tool_with_safe_defaults():
    tool = next(t for t in client.get("/tools", headers=_op()).json() if t["name"] == "replay_event")
    assert tool["kind"] == "write"
    props = tool["input_schema"]["properties"]
    assert props["dry_run"]["default"] is True and props["transform"]["default"] == "none"
    assert "event_id" in tool["input_schema"]["required"]


def test_viewer_cannot_replay():
    email = "viewer-replay@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Replay Viewer", "password": "Passw0rd123"})
    r = client.post("/tools/call", json={"tool": "replay_event", "arguments": {"event_id": _s()["single"][0]}},
                    headers=_headers(email, "Passw0rd123"))
    assert r.status_code == 403


def test_dry_run_is_the_default_and_writes_nothing():
    before = _orders_total()
    r = _replay(_s()["single"][0])
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["dry_run"] is True and result["outcome"] == "WOULD_BE_REJECTED"
    failed = [c for c in result["checks"] if not c["passed"]]
    assert [c["name"] for c in failed] == ["payload_valid_for_order_service"]
    assert "cartId_to_cart_id" in failed[0]["detail"]
    assert _orders_total() == before
    assert client.get("/idempotency-keys", headers=_op()).json()["total"] == 0


def test_plain_replay_is_rejected_then_the_transform_fixes_it():
    event_id, before = _s()["single"][1], _orders_total()
    rejected = _replay(event_id, dry_run=False)
    assert rejected.status_code == 422 and "cartId_to_cart_id" in rejected.json()["detail"]
    logged = client.get("/tool-calls", params={"tool": "replay_event", "status": "ERROR"}, headers=_op()).json()["items"][0]
    assert "cartId_to_cart_id" in logged["error"]

    preview = _replay(event_id, transform="cartId_to_cart_id").json()["result"]
    assert preview["outcome"] == "WOULD_CREATE_ORDER" and all(c["passed"] for c in preview["checks"])
    assert _orders_total() == before
    assert client.get("/events", params={"event_id": event_id}, headers=_op()).json()["items"][0]["status"] == "DEAD_LETTERED"


def test_real_replay_creates_one_order_and_a_repeat_does_nothing():
    event_id = _s()["single"][2]
    event = client.get("/events", params={"event_id": event_id}, headers=_op()).json()["items"][0]
    pid, before = event["payment_id"], _orders_total()

    first = _replay(event_id, **FIX)
    assert first.status_code == 200, first.text
    result = first.json()["result"]
    assert result["outcome"] == "ORDER_CREATED" and result["order"]["source"] == "AGENT_RECOVERY"
    assert result["idempotency_key"] == f"replay:{pid}" and result["acknowledged_duplicates"] == []
    assert _orders_total() == before + 1

    order = client.get("/orders", params={"payment_id": pid}, headers=_op()).json()["items"][0]
    payment = client.get("/payments", params={"payment_id": pid}, headers=_op()).json()["items"][0]
    assert order["order_id"] == result["order"]["order_id"] and order["source"] == "AGENT_RECOVERY"
    assert order["total_amount"] == payment["amount"] and order["customer_email"] == payment["customer_email"]
    assert payment["status"] == "CAPTURED"
    done = client.get("/events", params={"event_id": event_id}, headers=_op()).json()["items"][0]
    assert done["status"] == "CONSUMED" and done["processed_at"] and done["last_error"] is None

    again = _replay(event_id, **FIX).json()["result"]
    assert again["outcome"] == "ALREADY_DONE" and again["order"]["order_id"] == order["order_id"]
    assert _orders_total() == before + 1

    keys = client.get("/idempotency-keys", params={"target": pid}, headers=_op()).json()
    assert keys["total"] == 1 and keys["items"][0]["action"] == "replay_event"
    assert keys["items"][0]["caller_email"] == "operator@example.com"
    assert keys["items"][0]["result"]["order"]["order_id"] == order["order_id"]


def test_duplicate_events_never_create_a_second_order():
    first, second = _s()["dup"][0]
    pid = client.get("/events", params={"event_id": first}, headers=_op()).json()["items"][0]["payment_id"]
    result = _replay(first, **FIX).json()["result"]
    assert result["outcome"] == "ORDER_CREATED" and result["acknowledged_duplicates"] == [second]
    statuses = {e["event_id"]: e["status"] for e in client.get("/events", params={"payment_id": pid}, headers=_op()).json()["items"]}
    assert statuses == {first: "CONSUMED", second: "CONSUMED"}

    again = _replay(second, **FIX).json()["result"]
    assert again["outcome"] == "ALREADY_DONE" and again["order"]["order_id"] == result["order"]["order_id"]
    assert client.get("/orders", params={"payment_id": pid}, headers=_op()).json()["total"] == 1


def test_unsafe_requests_are_refused_without_changing_anything():
    s, before = _s(), _orders_total()
    expired = _replay(s["expired"], dry_run=False)
    assert expired.status_code == 409 and "EXPIRED" in expired.json()["detail"] and "refund_payment" in expired.json()["detail"]
    assert _replay(s["expired"]).json()["result"]["outcome"] == "WOULD_BE_REFUSED"

    consumed = _replay(s["consumed"], dry_run=False)
    assert consumed.status_code == 409 and "already processed" in consumed.json()["detail"]
    refunded = _replay(s["refunded"], transform="cartId_to_cart_id", dry_run=False)
    assert refunded.status_code == 409 and "REFUNDED" in refunded.json()["detail"]

    assert _replay("EVT-999999", dry_run=False).status_code == 404
    assert _replay(s["single"][3], transform="uppercase").status_code == 422
    assert _orders_total() == before


def test_reset_puts_the_victims_back():
    assert client.get("/orders", params={"source": "AGENT_RECOVERY", "limit": 1}, headers=_op()).json()["total"] >= 2
    _reset()
    assert client.get("/orders", params={"source": "AGENT_RECOVERY", "limit": 1}, headers=_op()).json()["total"] == 0
    assert client.get("/idempotency-keys", headers=_op()).json()["total"] == 0
    assert _orders_total() == 712
