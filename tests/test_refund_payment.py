import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Event, EventStatus, Order, Payment, PaymentStatus
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)
REASON = "order not recoverable: event payload expired"


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _op():
    return _headers("operator@example.com", "Operator12345")


def _reset():
    assert client.post("/demo/reset", json={"confirm": True}, headers=_headers("admin@example.com", "Admin12345")).status_code == 200


@pytest.fixture(scope="module", autouse=True)
def pristine_data():
    _reset()
    yield
    _reset()


def _refund(payment_id, **extra):
    args = {"payment_id": payment_id, "reason": REASON, **extra}
    return client.post("/tools/call", json={"tool": "refund_payment", "arguments": args}, headers=_op())


def _payment(pid):
    return client.get("/payments", params={"payment_id": pid}, headers=_op()).json()["items"][0]


def _refunded_total():
    return client.get("/payments", params={"status": "REFUNDED", "limit": 1}, headers=_op()).json()["total"]


def _scenario():
    with SessionLocal() as db:
        captured = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.CAPTURED)))
        ordered = set(db.scalars(select(Order.payment_id)))
        victims = captured - ordered

        def by_status(status):
            return sorted({e.payment_id for e in db.scalars(select(Event).where(Event.status == status)) if e.payment_id in victims})

        late = db.scalar(select(Order.payment_id).where(Order.source == "RETRY_JOB"))
        return dict(
            expired=by_status(EventStatus.EXPIRED),
            replayable=by_status(EventStatus.DEAD_LETTERED),
            support_refunded=db.scalar(select(Payment.payment_id).where(Payment.status == PaymentStatus.REFUNDED)),
            failed=db.scalar(select(Payment.payment_id).where(Payment.status == PaymentStatus.FAILED)),
            pending=db.scalar(select(Payment.payment_id).where(Payment.status == PaymentStatus.PENDING)),
            healthy=db.scalar(select(Order.payment_id).where(Order.source == "EVENT")),
            late=late,
        )


S = None


def _s():
    global S
    S = S or _scenario()
    return S


def test_it_is_a_write_tool_with_safe_defaults():
    tool = next(t for t in client.get("/tools", headers=_op()).json() if t["name"] == "refund_payment")
    assert tool["kind"] == "write" and "Irreversible" in tool["description"]
    assert tool["input_schema"]["properties"]["dry_run"]["default"] is True
    assert set(tool["input_schema"]["required"]) == {"payment_id", "reason"}


def test_viewer_cannot_refund():
    email = "viewer-refund@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Refund Viewer", "password": "Passw0rd123"})
    r = client.post("/tools/call", json={"tool": "refund_payment", "arguments": {"payment_id": _s()["expired"][0], "reason": REASON}},
                    headers=_headers(email, "Passw0rd123"))
    assert r.status_code == 403


def test_dry_run_is_the_default_and_writes_nothing():
    pid = _s()["expired"][0]
    r = _refund(pid)
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["dry_run"] is True and result["outcome"] == "WOULD_REFUND" and result["idempotency_key"] == f"refund:{pid}"
    assert all(c["passed"] for c in result["checks"])
    assert "EXPIRED" in next(c for c in result["checks"] if c["name"] == "replay_not_possible")["detail"]
    assert _payment(pid)["status"] == "CAPTURED" and _payment(pid)["refunded_at"] is None
    assert client.get("/idempotency-keys", params={"action": "refund_payment"}, headers=_op()).json()["total"] == 0


def test_real_refund_then_repeat_does_nothing():
    pid, before = _s()["expired"][0], _refunded_total()
    first = _refund(pid, dry_run=False)
    assert first.status_code == 200, first.text
    result = first.json()["result"]
    assert result["outcome"] == "REFUNDED"
    assert result["refund"]["refund_id"] == "RFD-" + pid.split("-")[1] and result["refund"]["reason"] == REASON
    paid = _payment(pid)
    assert paid["status"] == "REFUNDED" and paid["refunded_at"] and result["refund"]["amount"] == paid["amount"]
    assert _refunded_total() == before + 1

    stamp = paid["refunded_at"]
    again = _refund(pid, dry_run=False).json()["result"]
    assert again["outcome"] == "ALREADY_DONE" and again["refund"]["refund_id"] == result["refund"]["refund_id"]
    assert _payment(pid)["refunded_at"] == stamp and _refunded_total() == before + 1

    key = client.get("/idempotency-keys", params={"target": pid}, headers=_op()).json()["items"][0]
    assert key["action"] == "refund_payment" and key["caller_email"] == "operator@example.com"
    assert key["request"]["reason"] == REASON


def test_replay_and_refund_lock_each_other_out():
    s = _s()
    refunded_pid = s["expired"][0]  # already refunded in the previous test
    event = client.get("/events", params={"payment_id": refunded_pid}, headers=_op()).json()["items"][0]
    refused = client.post("/tools/call", json={"tool": "replay_event", "arguments": {
        "event_id": event["event_id"], "transform": "cartId_to_cart_id", "dry_run": False}}, headers=_op())
    assert refused.status_code == 409

    pid = s["replayable"][0]
    blocked = _refund(pid, dry_run=False)
    assert blocked.status_code == 409 and "replay_event" in blocked.json()["detail"]
    event_id = client.get("/events", params={"payment_id": pid}, headers=_op()).json()["items"][0]["event_id"]
    assert client.post("/tools/call", json={"tool": "replay_event", "arguments": {
        "event_id": event_id, "transform": "cartId_to_cart_id", "dry_run": False}}, headers=_op()).status_code == 200
    after = _refund(pid, dry_run=False)
    assert after.status_code == 409 and "both goods and money" in after.json()["detail"]
    assert _payment(pid)["status"] == "CAPTURED"


def test_unsafe_requests_are_refused_without_changing_anything():
    s, before = _s(), _refunded_total()
    expectations = {
        s["support_refunded"]: "not by this agent",
        s["failed"]: "never charged",
        s["pending"]: "never charged",
        s["healthy"]: "both goods and money",
        s["late"]: "both goods and money",
    }
    for pid, message in expectations.items():
        real = _refund(pid, dry_run=False)
        assert real.status_code == 409 and message in real.json()["detail"], (pid, real.text)
        assert _refund(pid).json()["result"]["outcome"] == "WOULD_BE_REFUSED"
    # a payment support already refunded gets only the relevant reason, not a replay hint
    assert "replay_event" not in _refund(s["support_refunded"], dry_run=False).json()["detail"]
    assert _refund("PAY-NOPE", dry_run=False).status_code == 404
    assert client.post("/tools/call", json={"tool": "refund_payment", "arguments": {"payment_id": s["expired"][1]}}, headers=_op()).status_code == 422
    assert _refund(s["expired"][1], reason="x").status_code == 422
    assert _refunded_total() == before


def test_refunding_all_expired_victims_is_repeatable_without_duplicates():
    expired = _s()["expired"]
    assert len(expired) == 8
    first_pass = [_refund(p, dry_run=False).json()["result"]["outcome"] for p in expired]
    assert first_pass.count("ALREADY_DONE") == 1 and first_pass.count("REFUNDED") == 7   # one done earlier
    assert [_refund(p, dry_run=False).json()["result"]["outcome"] for p in expired] == ["ALREADY_DONE"] * 8
    assert client.get("/idempotency-keys", params={"action": "refund_payment"}, headers=_op()).json()["total"] == 8
    assert _refunded_total() == 10 + 8


def test_reset_restores_the_payments():
    _reset()
    assert _refunded_total() == 10
    assert client.get("/idempotency-keys", headers=_op()).json()["total"] == 0
