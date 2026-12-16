import pytest
from fastapi.testclient import TestClient

from app.connectors.context import current_run
from app.connectors.registry import run_tool
from app.connectors.base import ToolExecutionError
from app.db.models import User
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


def _events(run_id="RUN-0001"):
    return client.get(f"/incidents/{run_id}/events", headers=_op()).json()


def test_only_operators_start_runs_and_alert_is_validated():
    email = "viewer-runs@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Run Viewer", "password": "Passw0rd123"})
    viewer = _headers(email, "Passw0rd123")
    assert client.post("/incidents/start", json={"alert": ALERT}, headers=viewer).status_code == 403
    assert client.post("/incidents/start", json={"alert": ALERT}).status_code in (401, 403)
    assert client.post("/incidents/start", json={"alert": "short"}, headers=_op()).status_code == 422
    assert client.get("/incidents", headers=viewer).status_code == 200


def test_run_completes_and_the_notebook_holds_cited_evidence():
    r = client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    assert r.status_code == 202 and r.json()["run_id"] == "RUN-0001"
    run = client.get("/incidents/RUN-0001", headers=_op()).json()
    assert run["status"] == "WAITING_APPROVAL" and run["error"] is None and run["started_by"] == "operator@example.com"

    state = run["state"]
    assert state["symptom"]["onset"] == "2026-12-15T09:15:00"
    assert state["symptom"]["latest_deployment"]["version"] == "v2.14.0"
    evidence = {e["tool"]: e for e in state["evidence"]}
    assert list(evidence) == ["search_logs", "list_deployments", "get_deployment_diff", "get_payments"]
    assert "cart_id" in evidence["search_logs"]["finding"] and "09:15:04" in evidence["search_logs"]["finding"]
    assert "checkout v2.14.0" in evidence["list_deployments"]["finding"] and "15 minutes" in evidence["list_deployments"]["finding"]
    assert "cart_id -> cartId" in evidence["get_deployment_diff"]["finding"]
    assert "not yet checked against orders" in evidence["get_payments"]["finding"]

    calls = client.get("/tool-calls", params={"run_id": "RUN-0001"}, headers=_op()).json()
    ids = {c["id"]: c for c in calls["items"]}
    assert calls["total"] == 21 and all(c["run_id"] == "RUN-0001" for c in ids.values())
    assert all(e["call_id"] in ids and ids[e["call_id"]]["tool"] == e["tool"] for e in state["evidence"])


def test_knowledge_is_retrieved_with_citations():
    state = client.get("/incidents/RUN-0001", headers=_op()).json()["state"]
    assert len(state["knowledge"]) == 3
    first = [h["doc_id"] for h in state["knowledge"][0]["hits"]]
    assert "INC-2025-031" in first and "event-schema-mismatch" in first
    assert state["knowledge"][2]["hits"][0]["doc_id"] == "replay-vs-refund"
    assert all({"doc_id", "section", "source", "score"} <= set(h) for k in state["knowledge"] for h in k["hits"])
    assert state["root_cause"]["hypothesis_id"] == "H1" and len(state["hypotheses"]) == 5


def test_timeline_is_ordered_and_pollable():
    events = _events()
    assert [e["id"] for e in events] == sorted(e["id"] for e in events)
    types = [e["type"] for e in events]
    assert types[0] == "run_started" and types[-1] == "awaiting_approval"
    steps = [e["step"] for e in events if e["type"] == "step_started"]
    assert steps == ["triage", "recall", "gather_evidence", "retrieve_knowledge", "validate_hypotheses", "reconcile", "plan"]
    assert types.count("tool_call") == types.count("tool_result") == 21
    cut = events[9]["id"]
    assert [e["id"] for e in client.get("/incidents/RUN-0001/events", params={"after": cut}, headers=_op()).json()] == [
        e["id"] for e in events if e["id"] > cut]
    assert client.get("/incidents/RUN-9999/events", headers=_op()).status_code == 404
    assert client.get("/incidents/RUN-9999", headers=_op()).status_code == 404


def test_agent_cannot_use_write_tools_until_a_plan_is_approved():
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == "operator@example.com").one()
        token = current_run.set("RUN-0001")
        try:
            with pytest.raises(ToolExecutionError) as err:
                run_tool(db, user, "refund_payment", {"payment_id": "PAY-100706", "reason": "should be blocked", "dry_run": False})
        finally:
            current_run.reset(token)
    assert err.value.status_code == 403 and "human approves" in err.value.message
    assert client.get("/payments", params={"payment_id": "PAY-100706"}, headers=_op()).json()["items"][0]["status"] == "CAPTURED"
    blocked = client.get("/tool-calls", params={"tool": "refund_payment", "status": "ERROR"}, headers=_op()).json()["items"][0]
    assert blocked["run_id"] == "RUN-0001"
    # the same call outside a run (an operator by hand) is still allowed
    assert client.post("/tools/call", json={"tool": "refund_payment", "arguments": {
        "payment_id": "PAY-100706", "reason": "manual dry run"}}, headers=_op()).status_code == 200


def test_a_failing_step_fails_the_run_with_a_plain_reason():
    _reset()
    assert client.post("/demo/reset", json={"confirm": True}, headers=_headers("admin@example.com", "Admin12345")).status_code == 200
    from sqlalchemy import delete
    from app.db.models import Order, Payment
    with SessionLocal() as db:
        db.execute(delete(Payment))   # no payments at all: the dashboard shows no gap
        db.execute(delete(Order))
        db.commit()
    r = client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    run = client.get(f"/incidents/{r.json()['run_id']}", headers=_op()).json()
    assert run["status"] == "FAILED" and run["current_step"] == "triage" and "nothing to investigate" in run["error"]
    assert _events(run["run_id"])[-1]["type"] == "run_failed"


def test_reset_clears_runs_and_events():
    _reset()
    assert client.get("/incidents", headers=_op()).json()["total"] == 0
