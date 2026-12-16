import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agent import plan as plan_mod
from app.agent.execution import ExecutionStopped, Guard
from app.connectors import faults
from app.db.models import IdempotencyKey, Notification, Order, Payment
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)
ALERT = "Customers report payment deducted but no order since 9:15"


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
def cleanup():
    yield
    _reset()


def _approved_run():
    _reset()
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    plan_hash = client.get("/incidents/RUN-0001/plan", headers=_op()).json()["hash"]
    assert client.post("/incidents/RUN-0001/approve", json={"plan_hash": plan_hash}, headers=_admin()).status_code == 200


def _execute():
    return client.post("/incidents/RUN-0001/execute", headers=_op())


def _run():
    return client.get("/incidents/RUN-0001", headers=_op()).json()


def _execution():
    return client.get("/incidents/RUN-0001/execution", headers=_op()).json()


def _events(*types):
    return [e for e in client.get("/incidents/RUN-0001/events", headers=_op()).json() if not types or e["type"] in types]


def _counts():
    with SessionLocal() as db:
        return (db.scalar(select(func.count()).select_from(Order)),
                db.scalar(select(func.count()).select_from(Payment).where(Payment.status == "REFUNDED")),
                db.scalar(select(func.count()).select_from(Notification)))


def test_only_an_approved_plan_can_be_executed():
    _reset()
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    pending = _execute()
    assert pending.status_code == 409 and "WAITING_APPROVAL" in pending.json()["detail"]
    assert client.get("/incidents/RUN-0001/execution", headers=_op()).status_code == 404
    assert _counts() == (712, 10, 0)

    email = "viewer-exec@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Exec Viewer", "password": "Passw0rd123"})
    assert client.post("/incidents/RUN-0001/execute", headers=_headers(email, "Passw0rd123")).status_code == 403
    assert client.post("/incidents/RUN-0001/execute").status_code in (401, 403)
    assert client.post("/incidents/RUN-9999/execute", headers=_op()).status_code == 404


def test_full_execution_recovers_all_98_and_verifies_the_result():
    _approved_run()
    assert _execute().status_code == 202
    run = _run()
    assert run["status"] == "EXECUTED" and run["error"] is None
    assert _counts() == (712 + 90, 10 + 8, 98)

    ex = _execution()
    assert ex["status"] == "EXECUTED" and ex["incident_ref"] == "INC-0001" and ex["totals"]["already_done"] == 0
    assert [s["tool"] for s in ex["steps"]] == ["replay_event", "replay_event", "refund_payment", "notify_customers",
                                                "notify_customers", "create_incident_report"]
    assert all(b["status"] == "VERIFIED" and b["verified"] for s in ex["steps"] for b in s["batches"])
    assert [b["outcomes"] for b in ex["steps"][1]["batches"]] == [{"ORDER_CREATED": n} for n in (25, 25, 25, 14)]
    v = ex["verification"]
    assert v["matches"] and v["after"]["REPLAY"] == v["after"]["REFUND"] == 0
    assert v["after"]["ALREADY_HEALED"] == 102 and v["after"]["ALREADY_REFUNDED"] == 18

    ticket = client.get("/incident-reports/INC-0001", headers=_op()).json()
    assert ticket["status"] == "MITIGATED" and ticket["impact"]["affected_payments"] == 98
    assert len(ticket["actions_taken"]) == 3 and ticket["root_cause"].startswith("The release changed")
    types = [e["type"] for e in _events()]
    assert types.count("batch_started") == types.count("batch_verified") == 10 and types[-1] == "execution_completed"
    assert "self_correction" not in types[types.index("execution_started"):]

    again = _execute()
    assert again.status_code == 409 and "EXECUTED" in again.json()["detail"]
    assert _counts() == (802, 18, 98)                                    # a second press changes nothing


def test_nothing_is_duplicated_in_the_data_after_execution():
    with SessionLocal() as db:
        per_payment = db.execute(select(Order.payment_id, func.count()).group_by(Order.payment_id).having(func.count() > 1)).all()
        keys = db.scalar(select(func.count()).select_from(IdempotencyKey).where(IdempotencyKey.action == "replay_event"))
        refunds = db.scalar(select(func.count()).select_from(IdempotencyKey).where(IdempotencyKey.action == "refund_payment"))
    assert per_payment == [] and keys == 90 and refunds == 8


def test_an_injected_failure_is_diagnosed_and_corrected_with_one_retry():
    _approved_run()
    armed = client.post("/demo/inject-failure", json={"fault": "replay_rejected", "at_call": 13}, headers=_admin())
    assert armed.status_code == 200 and armed.json()["armed"]["at_call"] == 13
    _execute()
    assert _run()["status"] == "EXECUTED" and _counts() == (802, 18, 98)

    failed = _events("action_failed")
    assert len(failed) == 1 and "missing required field cart_id" in failed[0]["message"]
    after = [e for e in _events() if e["id"] > failed[0]["id"]]
    assert [e["type"] for e in after[:3]] == ["knowledge", "self_correction", "batch_verified"]
    assert "event-schema-mismatch" in after[0]["message"] and "retrying it once" in after[1]["message"]
    assert faults.status() is None                                           # the fault fired once and disarmed itself
    ex = _execution()
    assert ex["status"] == "EXECUTED" and ex["totals"]["already_done"] == 0


def test_an_unfixable_failure_stops_safely_then_resumes_without_redoing_work(monkeypatch):
    _approved_run()
    client.post("/demo/inject-failure", json={"fault": "replay_rejected", "at_call": 40}, headers=_admin())
    monkeypatch.setattr(plan_mod, "transform_from_hint", lambda detail: None)         # the agent can find no allowed fix
    _execute()

    run = _run()
    assert run["status"] == "STOPPED" and "no fix within the approved plan applies" in run["error"]
    ex = _execution()
    assert ex["status"] == "STOPPED" and ex["stopped_reason"] == run["error"]
    steps = {s["step"]: s["batches"] for s in ex["steps"]}
    assert steps[1][0]["status"] == "VERIFIED" and steps[2][0]["status"] == "VERIFIED"
    assert steps[2][1]["status"] == "RUNNING"                           # stopped inside the second replay batch
    orders, refunded, outbox = _counts()
    assert 712 + 26 < orders < 712 + 90 and refunded == 10 and outbox == 0       # partway, refunds and messages untouched
    assert _events()[-1]["type"] == "execution_stopped"

    monkeypatch.undo()
    assert _execute().status_code == 202                                   # resume
    assert _run()["status"] == "EXECUTED" and _counts() == (802, 18, 98)
    resumed = _events("execution_started")[-1]
    assert resumed["message"].startswith("Resuming") and resumed["data"]["already_verified_batches"] == 2
    ex = _execution()
    assert ex["totals"]["already_done"] > 0                                 # actions done before the stop were recognised
    assert ex["verification"]["matches"]
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Order).where(Order.source == "AGENT_RECOVERY")) == 90


def test_the_guard_refuses_anything_outside_the_approved_plan():
    plan = client.get("/incidents/RUN-0001/plan", headers=_op()).json()
    guard = Guard(plan)
    event = plan["steps"][0]["batches"][0]["arguments"][0]["event_id"]
    guard.check("replay_event", {"event_id": event, "dry_run": False})
    guard.check("get_payments", {"limit": 1})                                           # reads are always fine
    for tool, args in [
        ("replay_event", {"event_id": "EVT-999999"}),
        ("refund_payment", {"payment_id": "PAY-100001"}),                                # a healthy customer
        ("notify_customers", {"payment_ids": ["PAY-100001"], "template": "REFUND_ISSUED"}),
        ("create_incident_report", {"incident_key": "something-else"}),
    ]:
        with pytest.raises(ExecutionStopped, match="not part of the approved plan"):
            guard.check(tool, args)


def test_fault_injection_is_admin_only_validated_and_cleared_by_reset():
    body = {"fault": "replay_rejected", "at_call": 5}
    assert client.post("/demo/inject-failure", json=body, headers=_op()).status_code == 403
    assert client.post("/demo/inject-failure", json={"fault": "meteor"}, headers=_admin()).status_code == 422
    assert client.post("/demo/inject-failure", json={"fault": "replay_rejected", "at_call": 0}, headers=_admin()).status_code == 422
    client.post("/demo/inject-failure", json=body, headers=_admin())
    assert faults.status()["at_call"] == 5
    assert client.delete("/demo/inject-failure", headers=_admin()).json() == {"armed": None} and faults.status() is None
    client.post("/demo/inject-failure", json=body, headers=_admin())
    _reset()
    assert faults.status() is None
