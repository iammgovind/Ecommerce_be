import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import settings
from app.db.models import Order, Payment
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)
ALERT = "Customers report payment deducted but no order since 9:15"
BAD_HASH = "0" * 64


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _op():
    return _headers("operator@example.com", "Operator12345")


def _admin():
    return _headers("admin@example.com", "Admin12345")


def _reset():
    assert client.post("/demo/reset", json={"confirm": True}, headers=_admin()).status_code == 200


@pytest.fixture(scope="module", autouse=True)
def pristine_data():
    yield
    _reset()


@pytest.fixture
def run():
    """A fresh run waiting for approval: RUN-0001 after a reset."""
    _reset()
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    return "RUN-0001"


def _plan(run_id="RUN-0001"):
    return client.get(f"/incidents/{run_id}/plan", headers=_op()).json()


def _post(action, body, headers=None, run_id="RUN-0001"):
    return client.post(f"/incidents/{run_id}/{action}", json=body, headers=headers or _admin())


def _status(run_id="RUN-0001"):
    return client.get(f"/incidents/{run_id}", headers=_op()).json()["status"]


def _untouched():
    with SessionLocal() as db:
        refunded = db.scalar(select(func.count()).select_from(Payment).where(Payment.status == "REFUNDED"))
        return db.scalar(select(func.count()).select_from(Order)), refunded


def test_approve_records_who_and_when_and_changes_no_data(run):
    plan = _plan()
    r = _post("approve", {"plan_hash": plan["hash"], "comment": "Reviewed the canary dry runs"})
    assert r.status_code == 200, r.text
    approved = r.json()
    assert approved["status"] == "APPROVED" and approved["approved_by"] == "admin@example.com" and approved["approved_at"]
    assert approved["hash"] == plan["hash"] and _status() == "APPROVED" and _plan()["status"] == "APPROVED"
    assert _untouched() == (712, 10)                                  # approval alone moves no money

    history = client.get("/incidents/RUN-0001/approvals", headers=_op()).json()
    assert [(h["decision"], h["plan_version"], h["actor_email"], h["comment"]) for h in history] == [
        ("APPROVED", 1, "admin@example.com", "Reviewed the canary dry runs")]
    types = [e["type"] for e in client.get("/incidents/RUN-0001/events", headers=_op()).json()]
    assert types[-1] == "plan_approved"


def test_a_decision_needs_the_current_hash_and_a_pending_plan(run):
    plan = _plan()
    stale = _post("approve", {"plan_hash": BAD_HASH})
    assert stale.status_code == 409 and "does not match" in stale.json()["detail"]
    assert _post("approve", {"plan_hash": "short"}).status_code == 422
    assert _status() == "WAITING_APPROVAL"

    assert _post("approve", {"plan_hash": plan["hash"]}).status_code == 200
    again = _post("approve", {"plan_hash": plan["hash"]})
    assert again.status_code == 409 and "not awaiting a decision" in again.json()["detail"]
    assert _post("reject", {"plan_hash": plan["hash"], "reason": "changed my mind"}).status_code == 409
    assert _post("edit", {"plan_hash": plan["hash"], "exclude_buckets": ["REFUND"]}).status_code == 409


def test_four_eyes_the_starter_cannot_approve_but_an_admin_can(run, monkeypatch):
    plan = _plan()
    own = _post("approve", {"plan_hash": plan["hash"]}, headers=_op())
    assert own.status_code == 403 and "Four eyes" in own.json()["detail"]
    assert _status() == "WAITING_APPROVAL"
    monkeypatch.setattr(settings, "allow_self_approval", True)
    assert _post("approve", {"plan_hash": plan["hash"]}, headers=_op()).status_code == 200


def test_viewers_and_anonymous_users_cannot_decide(run):
    email = "viewer-approval@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Approval Viewer", "password": "Passw0rd123"})
    viewer, h = _headers(email, "Passw0rd123"), _plan()["hash"]
    for action in ("approve", "reject", "edit"):
        assert _post(action, {"plan_hash": h, "reason": "no way", "exclude_buckets": ["REFUND"]}, headers=viewer).status_code == 403
    assert client.post("/incidents/RUN-0001/approve", json={"plan_hash": h}).status_code in (401, 403)
    assert client.get("/incidents/RUN-0001/approvals", headers=viewer).status_code == 200
    assert _post("approve", {"plan_hash": h}, run_id="RUN-9999").status_code == 404


def test_reject_ends_the_run_with_the_reason_and_no_changes(run):
    plan = _plan()
    assert _post("reject", {"plan_hash": plan["hash"], "reason": "no"}).status_code == 422          # reason too short
    r = _post("reject", {"plan_hash": plan["hash"], "reason": "Refund amounts need finance review"})
    assert r.status_code == 200 and r.json()["status"] == "REJECTED"
    state = client.get("/incidents/RUN-0001", headers=_op()).json()
    assert state["status"] == "COMPLETED" and state["state"]["outcome"] == "rejected, no changes made"
    assert _plan()["rejection_reason"] == "Refund amounts need finance review" and _untouched() == (712, 10)
    types = [e["type"] for e in client.get("/incidents/RUN-0001/events", headers=_op()).json()]
    assert types[-2:] == ["plan_rejected", "run_completed"]
    assert client.get("/incidents/RUN-0001/approvals", headers=_op()).json()[0]["decision"] == "REJECTED"


def test_edit_replans_a_smaller_version_that_needs_a_fresh_approval(run):
    v1 = _plan()
    r = _post("edit", {"plan_hash": v1["hash"], "exclude_buckets": ["REFUND"], "replay_batch_size": 10, "note": "Hold refunds"})
    assert r.status_code == 200, r.text
    v2 = r.json()
    assert v2["version"] == 2 and v2["status"] == "PENDING" and v2["hash"] != v1["hash"]
    assert v2["totals"]["payments"] == 90 and v2["totals"]["refund"]["payments"] == 0 and v2["totals"]["amount_inr"] == "514549.00"
    assert "refund_payment" not in [s["tool"] for s in v2["steps"]]
    replay = next(s for s in v2["steps"] if s["title"].startswith("Replay the remaining"))
    assert [len(b["payment_ids"]) for b in replay["batches"]] == [10] * 8 + [9]
    excluded = next(n for n in v2["not_touched"] if n["bucket"] == "EXCLUDED")
    assert excluded["payments"] == 8 and excluded["reason"] == "excluded by admin@example.com"
    assert v2["edits"]["note"] == "Hold refunds" and "refund" not in v2["canary_dry_run"]

    assert _status() == "WAITING_APPROVAL" and _plan()["hash"] == v2["hash"]            # an edit is not an approval
    assert _post("approve", {"plan_hash": v1["hash"]}).status_code == 409                # the old plan can no longer be approved
    state = client.get("/incidents/RUN-0001", headers=_op()).json()["state"]
    assert [p["status"] for p in state["plan_history"]] == ["SUPERSEDED"] and state["plan_history"][0]["hash"] == v1["hash"]
    types = [e["type"] for e in client.get("/incidents/RUN-0001/events", headers=_op()).json()]
    assert types[-2:] == ["plan_edited", "awaiting_approval"]

    assert _post("approve", {"plan_hash": v2["hash"]}).status_code == 200
    history = client.get("/incidents/RUN-0001/approvals", headers=_op()).json()
    assert [(h["decision"], h["plan_version"]) for h in history] == [("APPROVED", 2), ("EDITED", 1)]
    assert history[1]["details"]["new_version"] == 2 and _untouched() == (712, 10)


def test_excluding_specific_customers_and_edits_accumulate(run):
    v1 = _plan()
    ids = [p for b in v1["steps"][1]["batches"] for p in b["payment_ids"]][:3]
    v2 = _post("edit", {"plan_hash": v1["hash"], "exclude_payment_ids": ids}).json()
    assert v2["totals"]["replay"]["payments"] == 87 and v2["totals"]["payments"] == 95
    assert next(n for n in v2["not_touched"] if n["bucket"] == "EXCLUDED")["payment_ids"] == sorted(ids)
    v3 = _post("edit", {"plan_hash": v2["hash"], "exclude_buckets": ["REFUND"], "replay_batch_size": 5}).json()
    assert v3["version"] == 3 and v3["totals"]["payments"] == 87 and v3["edits"]["payment_ids"] == sorted(ids)
    v4 = _post("edit", {"plan_hash": v3["hash"], "replay_batch_size": 8}).json()
    assert v4["edits"]["replay_batch_size"] == 5                  # batches can only get smaller, never larger again


def test_edits_can_only_make_the_plan_safer(run):
    h = _plan()["hash"]
    assert _post("edit", {"plan_hash": h}).status_code == 422                                   # nothing to edit
    assert _post("edit", {"plan_hash": h, "replay_batch_size": 100}).status_code == 422          # larger than the default
    assert _post("edit", {"plan_hash": h, "exclude_buckets": ["HEALTHY"]}).status_code == 422
    unknown = _post("edit", {"plan_hash": h, "exclude_payment_ids": ["PAY-100001", "PAY-NOPE"]})
    assert unknown.status_code == 422 and "PAY-100001" in unknown.json()["detail"]               # not in the plan: cannot add or touch
    everything = _post("edit", {"plan_hash": h, "exclude_buckets": ["REPLAY", "REFUND"]})
    assert everything.status_code == 422 and "nothing is left to do" in everything.json()["detail"]
    assert _plan()["hash"] == h and _status() == "WAITING_APPROVAL" and len(_plan().get("steps", [])) == 6


def test_reset_clears_the_decision_history(run):
    _post("reject", {"plan_hash": _plan()["hash"], "reason": "Testing the reset"})
    _reset()
    assert client.get("/incidents", headers=_op()).json()["total"] == 0
    with SessionLocal() as db:
        from app.db.models import Approval
        assert db.scalar(select(func.count()).select_from(Approval)) == 0
