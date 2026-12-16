import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Event, EventStatus, IdempotencyKey, Order, Payment, PaymentStatus
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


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


def _tool(name, args):
    return client.post("/tools/call", json={"tool": name, "arguments": args}, headers=_op())


def _notify(ids, template="ORDER_RECOVERED", **extra):
    return _tool("notify_customers", {"payment_ids": ids, "template": template, **extra})


def _outbox(**params):
    return client.get("/notifications", params=params, headers=_op()).json()


def _scenario():
    with SessionLocal() as db:
        captured = set(db.scalars(select(Payment.payment_id).where(Payment.status == PaymentStatus.CAPTURED)))
        victims = captured - set(db.scalars(select(Order.payment_id)))
        parked = sorted(db.scalars(select(Event).where(Event.payment_id.in_(victims), Event.status == EventStatus.DEAD_LETTERED)),
                        key=lambda e: e.event_id)
        expired = sorted(e.payment_id for e in db.scalars(select(Event).where(Event.status == EventStatus.EXPIRED)))
        return dict(
            replay_event=parked[0].event_id, replay_pid=parked[0].payment_id,
            refund_pid=expired[0],
            support_refunded=db.scalar(select(Payment.payment_id).where(Payment.status == PaymentStatus.REFUNDED)),
            healthy=db.scalar(select(Order.payment_id).where(Order.source == "EVENT")),
            late=db.scalar(select(Order.payment_id).where(Order.source == "RETRY_JOB")),
            victim=parked[-1].payment_id,
        )


S = None


def _s():
    global S
    S = S or _scenario()
    return S


def test_tool_is_a_write_tool_with_safe_defaults():
    tool = next(t for t in client.get("/tools", headers=_op()).json() if t["name"] == "notify_customers")
    assert tool["kind"] == "write" and "outbox" in tool["description"]
    assert tool["input_schema"]["properties"]["dry_run"]["default"] is True
    assert set(tool["input_schema"]["required"]) == {"payment_ids", "template"}


def test_viewer_can_read_the_outbox_but_not_run_the_tool():
    email = "viewer-notify@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Notify Viewer", "password": "Passw0rd123"})
    viewer = _headers(email, "Passw0rd123")
    r = client.post("/tools/call", json={"tool": "notify_customers", "arguments": {}}, headers=viewer)
    assert r.status_code == 403 and client.get("/notifications", headers=viewer).status_code == 200


def test_nobody_is_messaged_before_anything_was_recovered():
    s = _s()
    r = _notify([s["victim"], s["healthy"], s["late"], "PAY-NOPE"]).json()["result"]
    assert r["dry_run"] is True and r["counts"] == {"SKIPPED": 4}
    reasons = {i["payment_id"]: i["reason"] for i in r["items"]}
    assert "no order exists" in reasons[s["victim"]]
    assert "not created by the recovery" in reasons[s["healthy"]] and "not created by the recovery" in reasons[s["late"]]
    assert reasons["PAY-NOPE"] == "payment not found"
    support = _notify([s["support_refunded"]], "REFUND_ISSUED").json()["result"]["items"][0]
    assert support["outcome"] == "SKIPPED" and "support" in support["reason"]


def test_dry_run_previews_the_exact_message_and_writes_nothing():
    s = _s()
    recovered = _tool("replay_event", {"event_id": s["replay_event"], "transform": "cartId_to_cart_id", "dry_run": False})
    order_id = recovered.json()["result"]["order"]["order_id"]
    r = _notify([s["replay_pid"]]).json()["result"]
    item = r["items"][0]
    assert r["counts"] == {"WOULD_SEND": 1} and item["outcome"] == "WOULD_SEND"
    assert item["subject"] == f"Your order {order_id} is confirmed"
    assert order_id in item["body"] and "INR " in item["body"] and item["customer_email"].endswith("@example.com")
    assert _outbox()["total"] == 0
    assert client.get("/idempotency-keys", params={"action": "notify_customers"}, headers=_op()).json()["total"] == 0


def test_real_send_is_idempotent_and_batches_succeed_partially():
    s = _s()
    ticket = _tool("create_incident_report", {
        "incident_key": "notify-test", "title": "Notification test incident", "severity": "SEV2",
        "summary": "Used to link notifications", "dry_run": False}).json()["result"]["incident_ref"]
    sent = _notify([s["replay_pid"]], incident_ref=ticket, dry_run=False).json()["result"]
    assert sent["counts"] == {"SENT": 1} and sent["items"][0]["notification_id"] == "NTF-000001"

    row = _outbox()["items"][0]
    assert row["payment_id"] == s["replay_pid"] and row["template"] == "ORDER_RECOVERED" and row["channel"] == "EMAIL"
    assert row["incident_ref"] == ticket and row["created_by"] == "operator@example.com"
    assert row["body"] == sent["items"][0]["body"]

    mixed = _notify([s["replay_pid"], s["healthy"], "PAY-NOPE", s["replay_pid"]], incident_ref=ticket, dry_run=False).json()["result"]
    assert len(mixed["items"]) == 3                                   # the duplicate id was dropped
    assert mixed["counts"] == {"ALREADY_SENT": 1, "SKIPPED": 2}
    assert mixed["items"][0]["notification_id"] == "NTF-000001" and _outbox()["total"] == 1


def test_refund_message_quotes_the_refund_reference():
    s = _s()
    assert _notify([s["refund_pid"]], "REFUND_ISSUED").json()["result"]["items"][0]["reason"] == "payment is CAPTURED, not refunded"
    refund = _tool("refund_payment", {"payment_id": s["refund_pid"], "reason": "payload expired", "dry_run": False}).json()["result"]["refund"]

    preview = _notify([s["refund_pid"]], "REFUND_ISSUED").json()["result"]["items"][0]
    assert preview["outcome"] == "WOULD_SEND" and refund["refund_id"] in preview["subject"]
    assert "3 to 5 business days" in preview["body"] and "INR " in preview["body"]
    done = _notify([s["refund_pid"]], "REFUND_ISSUED", dry_run=False).json()["result"]
    assert done["counts"] == {"SENT": 1} and done["items"][0]["notification_id"] == "NTF-000002"

    wrong = _notify([s["refund_pid"]], "ORDER_RECOVERED").json()["result"]["items"][0]
    assert wrong["outcome"] == "SKIPPED" and "no order exists" in wrong["reason"]
    assert _notify([s["replay_pid"]], "REFUND_ISSUED").json()["result"]["items"][0]["reason"] == "payment is CAPTURED, not refunded"


def test_bad_input_is_explained_in_plain_language():
    s = _s()
    unknown_ticket = _notify([s["replay_pid"]], incident_ref="INC-9999")
    assert unknown_ticket.status_code == 404 and "INC-9999" in unknown_ticket.json()["detail"]
    assert _notify([]).status_code == 422
    assert _notify([f"PAY-{n}" for n in range(201)]).status_code == 422
    assert _notify([s["victim"]], template="HELLO").status_code == 422
    assert _tool("notify_customers", {"payment_ids": [s["victim"]], "template": "ORDER_RECOVERED", "colour": "red"}).status_code == 422
    last = client.get("/tool-calls", params={"tool": "notify_customers"}, headers=_op()).json()["items"][0]
    assert last["status"] == "ERROR" and "colour" in last["error"]


def test_outbox_filters_and_history_line():
    assert _outbox()["total"] == 2
    assert _outbox(template="REFUND_ISSUED")["total"] == 1 and _outbox(template="ORDER_RECOVERED")["total"] == 1
    assert _outbox(payment_id=_s()["refund_pid"])["items"][0]["subject"].startswith("Your refund RFD-")
    assert _outbox(incident_ref="INC-0001")["total"] == 1
    email = _outbox(template="ORDER_RECOVERED")["items"][0]["customer_email"]
    assert _outbox(customer_email=email)["total"] >= 1 and len(_outbox(limit=1)["items"]) == 1
    assert client.get("/notifications", params={"template": "HELLO"}, headers=_op()).status_code == 422
    assert client.get("/notifications").status_code in (401, 403)
    sent = _notify([_s()["victim"]], dry_run=False).json()["result"]
    line = client.get("/tool-calls", params={"tool": "notify_customers", "status": "OK"}, headers=_op()).json()["items"][0]
    assert line["result_summary"] == "SKIPPED 1" and sent["counts"] == {"SKIPPED": 1}


def test_reset_clears_the_outbox_and_its_keys():
    _reset()
    assert _outbox()["total"] == 0
    with SessionLocal() as db:
        assert db.scalar(select(IdempotencyKey).where(IdempotencyKey.action == "notify_customers")) is None
