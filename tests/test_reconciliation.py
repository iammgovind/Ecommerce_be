from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agent import reconciliation as rec
from app.db.models import Event, Order, Payment
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)
ALERT = "Customers report payment deducted but no order since 9:15"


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


def _get(run="RUN-0001", **params):
    r = client.get(f"/incidents/{run}/reconciliation", params=params, headers=_op())
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(scope="module")
def result():
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    return _get(limit=200)


def test_buckets_match_the_answer_key(result):
    assert result["counts"] == {"REPLAY": 90, "REFUND": 8, "ALREADY_HEALED": 12, "ALREADY_REFUNDED": 10,
                                "HEALTHY": 0, "NOT_AFFECTED": 22, "MANUAL_REVIEW": 0}
    assert result["window_start"] == "2026-12-15T09:15:00" and result["examined"] == 142 == sum(result["counts"].values())
    assert result["needs_recovery"] == 98 and result["duplicates_flagged"] == 6
    assert result["counts"]["REPLAY"] + result["counts"]["REFUND"] + result["counts"]["ALREADY_HEALED"] + result["counts"]["ALREADY_REFUNDED"] == 120


def test_every_payment_is_in_exactly_one_bucket_and_money_adds_up(result):
    items = result["items"] + _get(limit=200, offset=200)["items"]
    assert len({i["payment_id"] for i in items}) == len(items) == 142
    assert Decimal(sum(Decimal(a) for a in result["amounts_inr"].values())) == sum(Decimal(i["amount"]) for i in items)
    with SessionLocal() as db:
        expected = db.scalar(select(Payment.amount).where(Payment.payment_id == "PAY-100701"))
    first = next(i for i in items if i["payment_id"] == "PAY-100701")     # paid at 09:15:01, before the first error
    assert first["bucket"] == "REPLAY" and Decimal(first["amount"]) == expected


def test_reason_codes_and_independent_check_against_the_database(result):
    items = _get(limit=200)["items"] + _get(limit=200, offset=200)["items"]
    reasons = {i["bucket"]: i["reason_code"] for i in items}
    assert reasons == {"REPLAY": "NO_ORDER_PAYLOAD_PARKED", "REFUND": "NO_ORDER_PAYLOAD_EXPIRED",
                       "ALREADY_HEALED": "ORDER_CREATED_BY_RETRY_JOB", "ALREADY_REFUNDED": "REFUNDED_BY_SUPPORT",
                       "NOT_AFFECTED": "PAYMENT_NOT_CAPTURED"}
    with SessionLocal() as db:
        ordered = set(db.scalars(select(Order.payment_id)))
        expired = {e.payment_id for e in db.scalars(select(Event).where(Event.status == "EXPIRED"))}
    replay = {i["payment_id"] for i in items if i["bucket"] == "REPLAY"}
    refund = {i["payment_id"] for i in items if i["bucket"] == "REFUND"}
    assert refund == expired and replay.isdisjoint(ordered | expired) and replay.isdisjoint(refund)


def test_duplicate_events_count_once(result):
    dup = _get(bucket="REPLAY", limit=200)["items"]
    flagged = [i for i in dup if i["duplicate_events"]]
    assert len(flagged) == 6 and all(len(i["event_ids"]) == 2 and i["duplicate_events"] == 1 for i in flagged)
    assert len(dup) == 90


def test_endpoint_filters_paging_and_errors(result):
    page = _get(bucket="REFUND", limit=3)
    assert page["filtered_total"] == 8 and len(page["items"]) == 3 and {i["bucket"] for i in page["items"]} == {"REFUND"}
    assert _get(bucket="REFUND", limit=3, offset=6)["items"].__len__() == 2
    assert client.get("/incidents/RUN-0001/reconciliation", params={"bucket": "MAGIC"}, headers=_op()).status_code == 422
    assert client.get("/incidents/RUN-9999/reconciliation", headers=_op()).status_code == 404
    assert client.get("/incidents/RUN-0001/reconciliation").status_code in (401, 403)


def test_run_records_the_reconciliation_on_the_timeline(result):
    run = client.get("/incidents/RUN-0001", headers=_op()).json()
    assert run["status"] == "WAITING_APPROVAL" and run["current_step"] == "plan"
    events = client.get("/incidents/RUN-0001/events", headers=_op()).json()
    done = [e for e in events if e["type"] == "reconciliation_completed"]
    assert len(done) == 1 and "90 to replay" in done[0]["message"] and "8 to refund" in done[0]["message"]
    assert [e["step"] for e in events if e["type"] == "step_started"][-1] == "plan"
    assert client.get("/tool-calls", params={"run_id": "RUN-0001", "limit": 1}, headers=_op()).json()["total"] == 21


def _payment(pid, status="CAPTURED"):
    return {"payment_id": pid, "status": status, "amount": "100.00", "created_at": "2026-12-15T09:20:00"}


def _event(status, payload=True):
    return {"event_id": "EVT-1", "status": status, "payload": {"x": 1} if payload else None}


def test_classification_rules_including_the_odd_cases():
    order = lambda source: {"order_id": "ORD-1", "source": source}  # noqa: E731
    cases = [
        (_payment("P1"), order("EVENT"), [], "HEALTHY"),
        (_payment("P2"), order("AGENT_RECOVERY"), [], "ALREADY_HEALED"),
        (_payment("P3"), None, [_event("CONSUMED")], "MANUAL_REVIEW"),            # consumed but no order
        (_payment("P4"), None, [], "MANUAL_REVIEW"),                                 # no event at all
        (_payment("P5", "REFUNDED"), order("EVENT"), [], "MANUAL_REVIEW"),         # refunded and fulfilled
        (_payment("P6"), None, [_event("DEAD_LETTERED", payload=False)], "MANUAL_REVIEW"),
        (_payment("P7"), None, [_event("DEAD_LETTERED"), _event("EXPIRED", False)], "REPLAY"),
        (_payment("P8", "PENDING"), None, [], "NOT_AFFECTED"),
    ]
    for payment, o, events, bucket in cases:
        assert rec.classify(payment, o, events)["bucket"] == bucket, payment["payment_id"]


def test_self_check_refuses_bad_numbers():
    item = rec.classify(_payment("P1"), None, [_event("DEAD_LETTERED")])
    with pytest.raises(rec.ReconciliationError, match="more than once"):
        rec.summarize([item, item], "2026-12-15T09:15:00")
    with pytest.raises(rec.ReconciliationError, match="do not add up"):
        rec.summarize([{**item, "payment_id": "P2", "bucket": "SOMEWHERE_ELSE"}], "2026-12-15T09:15:00")


def test_a_failed_self_check_fails_the_run_with_a_plain_reason(monkeypatch):
    _reset()

    def broken(items, start):
        raise rec.ReconciliationError("the buckets do not add up to the payments examined")

    monkeypatch.setattr(rec, "summarize", broken)
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    run = client.get("/incidents/RUN-0001", headers=_op()).json()
    assert run["status"] == "FAILED" and run["current_step"] == "reconcile" and "failed its own check" in run["error"]
