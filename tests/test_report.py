import pytest
from fastapi.testclient import TestClient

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


def _reset(clear_memory=True):
    assert client.post("/demo/reset", json={"confirm": True, "clear_memory": clear_memory}, headers=_admin()).status_code == 200


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    _reset()


def _executed_run(edit=None):
    _reset(clear_memory=False if edit == "keep" else True)
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    plan = client.get("/incidents/RUN-0001/plan", headers=_op()).json()
    if isinstance(edit, dict):
        plan = client.post("/incidents/RUN-0001/edit", json={"plan_hash": plan["hash"], **edit}, headers=_admin()).json()
    assert client.post("/incidents/RUN-0001/approve", json={"plan_hash": plan["hash"], "comment": "ok"}, headers=_admin()).status_code == 200
    client.post("/incidents/RUN-0001/execute", headers=_op())


def _finalize():
    return client.post("/incidents/RUN-0001/finalize", headers=_op())


def test_finalize_needs_an_executed_run_and_the_right_role():
    _reset()
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    early = _finalize()
    assert early.status_code == 409 and "WAITING_APPROVAL" in early.json()["detail"]
    assert client.get("/incidents/RUN-0001/report", headers=_op()).status_code == 404

    email = "viewer-report@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Report Viewer", "password": "Passw0rd123"})
    assert client.post("/incidents/RUN-0001/finalize", headers=_headers(email, "Passw0rd123")).status_code == 403
    assert client.post("/incidents/RUN-0001/finalize").status_code in (401, 403)
    assert client.post("/incidents/RUN-9999/finalize", headers=_op()).status_code == 404
    assert client.get("/incidents/RUN-9999/report", headers=_op()).status_code == 404


@pytest.fixture(scope="module")
def report():
    _executed_run()
    r = _finalize()
    assert r.status_code == 200, r.text
    return r.json()


def test_the_headline_and_numbers_come_from_the_records(report):
    assert report["headline"] == "98 of 98 customers recovered (INR 557994.00); nothing left open."
    rec = report["recovery"]
    assert rec["customers_recovered"] == 98 and rec["customers_open"] == 0 and rec["customers_notified"] == 98
    assert rec["orders_created"] == {"payments": 90, "amount_inr": "514549.00"}
    assert rec["refunds_issued"] == {"payments": 8, "amount_inr": "43445.00"}
    assert rec["ticket"] == {"incident_ref": "INC-0001", "status": "RESOLVED"}
    assert report["root_cause"].startswith("The release changed the event format") and report["root_cause_confidence"] == 1.0
    ba = report["before_after"]
    assert (ba["before"]["REPLAY"], ba["before"]["REFUND"], ba["after"]["REPLAY"], ba["after"]["REFUND"]) == (90, 8, 0, 0)
    assert (ba["after"]["ALREADY_HEALED"], ba["after"]["ALREADY_REFUNDED"], ba["after"]["NOT_AFFECTED"]) == (102, 18, 22)
    assert {n["bucket"] for n in report["left_alone"]} == {"ALREADY_HEALED", "ALREADY_REFUNDED", "NOT_AFFECTED"}
    assert [h["id"] for h in report["hypotheses"]] == ["H1", "H2", "H3", "H4", "H5"]
    assert client.get("/incidents/RUN-0001/report", headers=_op()).json() == report


def test_story_and_agent_timelines_are_kept_separate(report):
    assert [t["at"] for t in report["story_timeline"]] == ["2026-12-15T09:00:00", "2026-12-15T09:15:04"]
    assert report["story_minutes"]["release_to_first_error"] == 15
    events = [t["event"] for t in report["agent_timeline"]]
    assert events[0].startswith("Investigation started") and any("approved" in e for e in events) and "Execution completed" in events[-1]
    assert all(v is not None and v >= 0 for v in report["agent_minutes"].values())


def test_safety_record_proves_nothing_was_duplicated(report):
    s = report["safety"]
    assert s["duplicate_orders"] == 0 and s["final_reconciliation_matched"] is True
    assert s["real_writes"] == 102 and s["dry_runs"] > s["real_writes"] // 2
    assert s["failures_seen"] == 0 and s["repeats_recognised_as_already_done"] == 0 and s["tool_calls"] > 200
    assert [(a["decision"], a["by"], a["plan_version"]) for a in report["approvals"]] == [("APPROVED", "admin@example.com", 1)]


def test_recommendations_are_prioritised_and_cited_to_real_documents(report):
    docs = {d["doc_id"]: d["source"] for d in client.get("/knowledge/documents", headers=_op()).json()}
    titles = [r["title"] for r in report["recommendations"]]
    assert titles[0].startswith("Add producer and consumer contract tests") and any(t.startswith("Alert when payments") for t in titles)
    assert [r["id"] for r in report["recommendations"]] == [f"R{n}" for n in range(1, 8)]
    for r in report["recommendations"]:
        assert r["priority"] in ("HIGH", "MEDIUM", "LOW") and r["owner"] and r["why"] and r["citations"]
        assert all(c["doc_id"] in docs and c["source"] == docs[c["doc_id"]] for c in r["citations"])
    why = " ".join(r["why"] for r in report["recommendations"])
    assert "field renamed: cart_id -> cartId" in why and "8 event payloads had expired" in why     # facts, not boilerplate


def test_finalize_resolves_the_ticket_closes_the_run_and_is_idempotent(report):
    ticket = client.get("/incident-reports/INC-0001", headers=_op()).json()
    assert ticket["status"] == "RESOLVED" and ticket["resolved_at"]
    assert ticket["recommendations"] == [r["title"] for r in report["recommendations"]]
    assert client.get("/incidents/RUN-0001", headers=_op()).json()["status"] == "COMPLETED"
    types = [e["type"] for e in client.get("/incidents/RUN-0001/events", headers=_op()).json()]
    assert types[-3:] == ["report_ready", "lesson_saved", "run_completed"]

    again = _finalize()
    assert again.status_code == 200 and again.json() == report
    assert client.get("/memory/lessons", headers=_op()).json()["total"] == 1
    assert len(client.get("/incident-reports/INC-0001", headers=_op()).json()["timeline"]) == len(ticket["timeline"])


def test_a_lesson_is_saved_to_memory_and_survives_a_data_reset(report):
    page = client.get("/memory/lessons", headers=_op()).json()
    lesson = page["items"][0]
    assert page["total"] == 1 and lesson["lesson_id"] == "LSN-0001" and lesson["run_id"] == "RUN-0001"
    assert lesson["root_cause_id"] == "H1" and lesson["approved_by"] == "admin@example.com"
    assert lesson["title"].startswith("checkout v2.14.0:") and "cart_id" in " ".join(lesson["signals"])
    assert "transform 'cartId_to_cart_id'" in lesson["what_fixed"]
    assert any("timeout" in t and "rejected" in t for t in lesson["tricky"])        # the plausible-but-wrong suspect is remembered
    assert lesson["outcome"] == {"customers_recovered": 98, "amount_inr": "557994.00", "duplicate_orders": 0}
    assert client.get("/memory/lessons", params={"root_cause_id": "H2"}, headers=_op()).json()["total"] == 0

    plain = client.post("/demo/reset", json={"confirm": True}, headers=_admin()).json()
    assert plain["kept"] == ["users", "revoked_tokens", "lessons"]
    assert client.get("/memory/lessons", headers=_op()).json()["total"] == 1       # memory outlives the incident data
    assert client.get("/incidents", headers=_op()).json()["total"] == 0
    wiped = client.post("/demo/reset", json={"confirm": True, "clear_memory": True}, headers=_admin()).json()
    assert wiped["kept"] == ["users", "revoked_tokens"]
    assert client.get("/memory/lessons", headers=_op()).json()["total"] == 0
    assert client.get("/memory/lessons").status_code in (401, 403)


def test_an_edited_plan_executes_and_is_reported_honestly_with_what_is_still_open():
    _executed_run(edit={"exclude_buckets": ["REFUND"], "note": "hold refunds"})
    assert client.get("/incidents/RUN-0001", headers=_op()).json()["status"] == "EXECUTED"
    rep = _finalize().json()
    assert rep["headline"] == "90 of 98 customers recovered (INR 514549.00); 8 left open by the approver's edits."
    assert rep["recovery"]["customers_open"] == 8 and rep["recovery"]["customers_notified"] == 90
    assert rep["before_after"]["after"]["REFUND"] == 8                    # the 8 are still waiting, and the report says so
    assert any(n["bucket"] == "EXCLUDED" and n["payments"] == 8 for n in rep["left_alone"])
    assert [a["decision"] for a in rep["approvals"]] == ["EDITED", "APPROVED"] and rep["approvals"][1]["plan_version"] == 2
