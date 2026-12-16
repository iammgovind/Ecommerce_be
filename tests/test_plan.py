import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agent import plan as plan_mod
from app.db.models import Order, Payment, ToolCall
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


@pytest.fixture(scope="module")
def plan():
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    r = client.get("/incidents/RUN-0001/plan", headers=_op())
    assert r.status_code == 200, r.text
    return r.json()


def test_the_run_pauses_for_approval_and_changes_nothing(plan):
    run = client.get("/incidents/RUN-0001", headers=_op()).json()
    assert run["status"] == "WAITING_APPROVAL" and run["current_step"] == "plan" and run["error"] is None
    types = [e["type"] for e in client.get("/incidents/RUN-0001/events", headers=_op()).json()]
    assert types[-3:] == ["plan_ready", "step_completed", "awaiting_approval"] and "run_completed" not in types
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 712
        assert db.scalar(select(func.count()).select_from(Payment).where(Payment.status == "REFUNDED")) == 10
        writes = db.scalars(select(ToolCall).where(ToolCall.kind == "write", ToolCall.run_id == "RUN-0001")).all()
    assert writes and all(c.arguments.get("dry_run", True) is True for c in writes)        # only dry runs


def test_totals_and_limits_match_the_reconciliation(plan):
    assert plan["status"] == "PENDING" and plan["version"] == 1
    t = plan["totals"]
    assert t["payments"] == 98 and t["replay"] == {"payments": 90, "amount_inr": "514549.00"}
    assert t["refund"] == {"payments": 8, "amount_inr": "43445.00"} and t["amount_inr"] == "557994.00"
    assert t["duplicate_events_acknowledged"] == 6
    assert plan["limits"] == {"max_payments": 98, "max_amount_inr": "560000.00", "within_limits": True}
    assert "98 customers" in plan["summary"] and plan["root_cause"].startswith("The release changed the event format")


def test_steps_batches_and_every_payment_appears_exactly_once(plan):
    steps = {s["step"]: s for s in plan["steps"]}
    assert [s["tool"] for s in plan["steps"]] == [
        "replay_event", "replay_event", "refund_payment", "notify_customers", "notify_customers", "create_incident_report"]
    assert [len(b["payment_ids"]) for b in steps[1]["batches"]] == [1]
    assert [len(b["payment_ids"]) for b in steps[2]["batches"]] == [25, 25, 25, 14]
    assert [len(b["payment_ids"]) for b in steps[3]["batches"]] == [4, 4]
    assert all(s["dry_run_first"] for s in plan["steps"])
    replayed = [p for s in (1, 2) for b in steps[s]["batches"] for p in b["payment_ids"]]
    refunded = [p for b in steps[3]["batches"] for p in b["payment_ids"]]
    assert len(replayed) == len(set(replayed)) == 90 and len(refunded) == len(set(refunded)) == 8
    assert not set(replayed) & set(refunded)
    args = steps[1]["batches"][0]["arguments"][0]
    assert args["transform"] == "cartId_to_cart_id" and args["dry_run"] is False and args["event_id"].startswith("EVT-")
    assert steps[3]["batches"][0]["arguments"][0]["reason"] == plan_mod.REFUND_REASON


def test_what_is_left_alone_is_listed_with_reasons(plan):
    left = {n["bucket"]: n for n in plan["not_touched"]}
    assert {b: n["payments"] for b, n in left.items()} == {"ALREADY_HEALED": 12, "ALREADY_REFUNDED": 10, "NOT_AFFECTED": 22}
    assert "retry job" in left["ALREADY_HEALED"]["reason"] and "support" in left["ALREADY_REFUNDED"]["reason"]
    assert plan["manual_review"] == []


def test_canary_dry_runs_found_the_transform_by_itself(plan):
    replay = plan["canary_dry_run"]["replay"]
    assert replay["first_attempt"] == "WOULD_BE_REJECTED" and replay["transform"] == "cartId_to_cart_id"
    assert replay["outcome"] == "WOULD_CREATE_ORDER" and all(c["passed"] for c in replay["checks"])
    assert plan["canary_dry_run"]["refund"]["outcome"] == "WOULD_REFUND"
    events = client.get("/incidents/RUN-0001/events", headers=_op()).json()
    fixed = [e for e in events if e["type"] == "self_correction"]
    assert len(fixed) == 1 and fixed[0]["data"]["fix"] == "cartId_to_cart_id"


def test_risks_are_cited_to_real_documents(plan):
    assert len(plan["risks"]) == 5
    docs = {d["doc_id"]: d for d in client.get("/knowledge/documents", headers=_op()).json()}
    for r in plan["risks"]:
        assert r["citation"]["doc_id"] in docs and r["citation"]["source"] == docs[r["citation"]["doc_id"]]["source"]
        assert r["risk"] and r["mitigation"]


def test_hash_ties_an_approval_to_exactly_this_plan(plan):
    assert plan["hash"] == plan_mod.content_hash(plan)
    changed = {**plan, "totals": {**plan["totals"], "payments": 99}}
    assert plan_mod.content_hash(changed) != plan["hash"]
    assert plan_mod.content_hash({**plan, "status": "APPROVED"}) == plan["hash"]      # status is not part of the content


def test_access_and_unknown_runs(plan):
    assert client.get("/incidents/RUN-9999/plan", headers=_op()).status_code == 404
    assert client.get("/incidents/RUN-0001/plan").status_code in (401, 403)


def test_helpers():
    assert plan_mod.transform_from_hint("missing field; Try transform 'cartId_to_cart_id'") == "cartId_to_cart_id"
    assert plan_mod.transform_from_hint("no hint here") is None and plan_mod.transform_from_hint(None) is None
    assert plan_mod._batches(list(range(5)), 2) == [[0, 1], [2, 3], [4]]


def test_a_plan_over_the_limits_is_refused_and_fails_the_run(monkeypatch):
    _reset()
    monkeypatch.setattr(plan_mod, "MAX_PAYMENTS", 50)
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    run = client.get("/incidents/RUN-0001", headers=_op()).json()
    assert run["status"] == "FAILED" and run["current_step"] == "plan"
    assert "Plan refused" in run["error"] and "limits of 50 payments" in run["error"]
    assert client.get("/incidents/RUN-0001/plan", headers=_op()).status_code == 404
