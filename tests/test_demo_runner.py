import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.db.models import IdempotencyKey, Order
from app.db.session import SessionLocal
from app.evaluation import answer_key
from app.main import app
from scripts.run_demo import DemoError, run_demo

client = TestClient(app)


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _op():
    return _headers("operator@example.com", "Operator12345")


def _admin():
    return _headers("admin@example.com", "Admin12345")


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    client.post("/demo/reset", json={"confirm": True, "clear_memory": True}, headers=_admin())


def _play(**kwargs):
    lines: list[str] = []
    result = run_demo(client, say=lines.append, live=False, **kwargs)
    return result, "\n".join(lines)


def _checks(result):
    return {c["id"]: c for c in result["evaluation"]["checks"]}


def test_the_answer_key_matches_the_data_generator_and_is_readable_by_everyone():
    key = client.get("/evaluation/answer-key", headers=_op()).json()
    assert key["root_cause"] == "H1" and key["customers_needing_recovery"] == 98
    assert key["counts"] == {"REPLAY": 90, "REFUND": 8, "ALREADY_HEALED": 12, "ALREADY_REFUNDED": 10,
                             "HEALTHY": 0, "MANUAL_REVIEW": 0, "NOT_AFFECTED": 22}
    assert key["amounts_inr"] == {"REPLAY": "514549.00", "REFUND": "43445.00"} and key["baseline"] == {"orders": 712, "refunded_payments": 10}
    assert "replay_payment_ids" not in key and len(answer_key(include_ids=True)["replay_payment_ids"]) == 90
    assert client.get("/evaluation/answer-key").status_code in (401, 403)


def test_the_full_demo_with_an_injected_failure_passes_the_whole_scoreboard():
    result, out = _play(inject_failure=True, fresh_memory=True)
    assert result["outcome"] == "recovered" and result["headline"].startswith("98 of 98 customers recovered")
    ev = result["evaluation"]
    assert ev["ok"] and ev["failed"] == 0 and ev["passed"] == 16 and ev["skipped"] == 1
    checks = _checks(result)
    assert checks["memory"]["status"] == "SKIP" and checks["self_correction"]["status"] == "PASS"
    assert checks["idempotency_probe"]["status"] == "PASS" and checks["approval_first"]["status"] == "PASS"
    for moment in ("== 1. Reset", "== 3. The agent investigates", "== 5. The human decision", "== 7. Prove idempotency", "== 9. Scoreboard"):
        assert moment in out
    assert "refused (Four eyes" in out and "nothing changed" in out and "Fault armed" in out
    assert "[self_correction]" in out and "[action_failed]" in out and "Ticket INC-0001 is RESOLVED" in out
    assert out.count("[hypothesis_tested]") == 5                # the second watch resumed instead of replaying the history


def test_a_second_run_recalls_the_first_and_the_scoreboard_proves_nothing_was_skipped():
    result, out = _play()                                       # memory kept from the previous demo
    assert result["evaluation"]["ok"] and result["evaluation"]["failed"] == 0
    memory = _checks(result)["memory"]
    assert memory["status"] == "PASS" and memory["actual"]["tested"] == 5
    assert "[memory_recalled] I have seen something like this before: LSN-0001" in out
    assert "Memory: The recalled cause was confirmed" in out
    assert _checks(result)["self_correction"]["status"] == "SKIP"


def test_the_edit_scenario_holds_the_refunds_and_still_passes():
    result, out = _play(scenario="edit")
    assert result["outcome"] == "recovered" and "90 of 98 customers recovered" in result["headline"]
    assert "An edit is not an approval" in out and "Version 2" in out
    assert result["evaluation"]["ok"] and result["evaluation"]["failed"] == 0
    assert _checks(result)["after_execution"]["actual"]["refunded_payments"] == 10          # no refunds were issued


def test_the_reject_scenario_changes_nothing_and_skips_what_never_happened():
    result, out = _play(scenario="reject")
    assert result["outcome"] == "rejected" and "The admin rejects the plan" in out
    ev = result["evaluation"]
    assert ev["ok"] and ev["failed"] == 0
    checks = _checks(result)
    assert checks["victims"]["status"] == "PASS" and checks["after_execution"]["status"] == "SKIP"
    assert checks["after_execution"]["detail"] == "the run has not been executed"
    orders = client.get("/orders", params={"limit": 1}, headers=_op()).json()["total"]
    assert orders == 712


def test_the_demo_stops_with_a_clear_message_when_something_is_wrong():
    class Broken(TestClient):
        def request(self, method, url, **kw):
            if url == "/summary":
                return super().request(method, "/health-does-not-exist", **kw)
            return super().request(method, url, **kw)

    with pytest.raises(DemoError, match="returned 404"):
        run_demo(Broken(app), say=lambda _: None, live=False)


def test_the_evaluation_catches_real_damage():
    _play()                                                      # a clean, finished run
    ok = client.get("/evaluation/run", headers=_admin()).json()
    assert ok["ok"] and ok["failed"] == 0

    with SessionLocal() as db:                                    # a stray duplicate order and a lost idempotency key
        victim = db.scalar(select(Order).where(Order.source == "AGENT_RECOVERY").limit(1))
        db.add(Order(order_id="ORD-DUPLICATE", payment_id="PAY-DUPLICATE", cart_id=victim.cart_id, customer_email="x@example.com",
                     total_amount=1, source="AGENT_RECOVERY", created_at=victim.created_at))
        db.execute(delete(IdempotencyKey).where(IdempotencyKey.key == f"replay:{victim.payment_id}"))
        db.commit()
    bad = client.get("/evaluation/run", headers=_admin()).json()
    failed = {c["id"] for c in bad["checks"] if c["status"] == "FAIL"}
    assert not bad["ok"] and {"after_execution", "idempotency_keys"} <= failed


def test_evaluation_endpoint_access_and_a_run_that_has_barely_started():
    assert client.get("/evaluation/run", headers=_op()).status_code == 403
    assert client.get("/evaluation/run").status_code in (401, 403)
    client.post("/demo/reset", json={"confirm": True}, headers=_admin())
    assert client.get("/evaluation/run", headers=_admin()).status_code == 404            # nothing to evaluate
    client.post("/incidents/start", json={"alert": "Customers report payment deducted but no order since 9:15"}, headers=_op())
    partial = client.get("/evaluation/run", headers=_admin()).json()
    assert partial["run_status"] == "WAITING_APPROVAL" and partial["failed"] == 0 and partial["skipped"] >= 8
    assert client.get("/evaluation/run", params={"run_id": "RUN-9999"}, headers=_admin()).status_code == 404
