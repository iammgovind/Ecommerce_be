import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
KEY = "checkout-2026-12-15-v2.14.0"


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


def _create(**extra):
    args = {
        "incident_key": KEY, "title": "Payments captured but orders missing after checkout v2.14.0",
        "severity": "SEV1", "summary": "From 09:15 customers were charged but no order was created.",
        "impact": {"affected_payments": 120, "amount_inr": "621535.00"}, **extra,
    }
    return client.post("/tools/call", json={"tool": "create_incident_report", "arguments": args}, headers=_op())


def _update(ref="INC-0001", **extra):
    args = {"incident_ref": ref, **extra}
    return client.post("/tools/call", json={"tool": "update_incident_report", "arguments": args}, headers=_op())


def _tickets(**params):
    return client.get("/incident-reports", params=params, headers=_op()).json()


def _ticket(ref="INC-0001"):
    return client.get(f"/incident-reports/{ref}", headers=_op()).json()


def test_tools_are_write_tools_with_safe_defaults():
    tools = {t["name"]: t for t in client.get("/tools", headers=_op()).json()}
    for name in ("create_incident_report", "update_incident_report"):
        assert tools[name]["kind"] == "write"
        assert tools[name]["input_schema"]["properties"]["dry_run"]["default"] is True
    assert {"incident_key", "title", "severity", "summary"} <= set(tools["create_incident_report"]["input_schema"]["required"])
    assert "update_key" in tools["update_incident_report"]["input_schema"]["required"]


def test_viewer_can_read_but_not_run_tools():
    email = "viewer-incidents@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Incident Viewer", "password": "Passw0rd123"})
    viewer = _headers(email, "Passw0rd123")
    r = client.post("/tools/call", json={"tool": "create_incident_report", "arguments": {}}, headers=viewer)
    assert r.status_code == 403
    assert client.get("/incident-reports", headers=viewer).status_code == 200


def test_create_defaults_to_dry_run_and_writes_nothing():
    r = _create()
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["dry_run"] is True and result["outcome"] == "WOULD_CREATE" and result["incident_ref"] == "INC-0001"
    assert result["report"] is None and _tickets()["total"] == 0
    assert client.get("/idempotency-keys", params={"action": "create_incident_report"}, headers=_op()).json()["total"] == 0


def test_create_is_idempotent_by_key():
    first = _create(dry_run=False).json()["result"]
    assert first["outcome"] == "CREATED" and first["incident_ref"] == "INC-0001"
    report = first["report"]
    assert report["status"] == "OPEN" and report["severity"] == "SEV1" and report["created_by"] == "operator@example.com"
    assert report["impact"] == {"affected_payments": 120, "amount_inr": "621535.00"}
    assert [t["note"] for t in report["timeline"]] == ["Ticket created"]
    assert _ticket() == client.get("/incident-reports/INC-0001", headers=_op()).json()

    again = _create(dry_run=False).json()["result"]
    assert again["outcome"] == "ALREADY_DONE" and again["incident_ref"] == "INC-0001" and _tickets()["total"] == 1
    other = _create(incident_key="a-second-incident", dry_run=False).json()["result"]
    assert other["incident_ref"] == "INC-0002" and _tickets()["total"] == 2


def test_update_flow_is_idempotent_and_moves_forward_only():
    preview = _update(update_key="root-cause-found", status="MITIGATED", root_cause="Event field renamed in v2.14.0").json()["result"]
    assert preview["dry_run"] is True and preview["outcome"] == "WOULD_UPDATE"
    assert preview["changes"] == ["status OPEN -> MITIGATED", "root cause set"]
    assert _ticket()["status"] == "OPEN" and _ticket()["root_cause"] is None

    done = _update(update_key="root-cause-found", status="MITIGATED", root_cause="Event field renamed in v2.14.0",
                   add_actions=["Replayed 90 events", "Refunded 8 payments"], note="Recovery executed",
                   dry_run=False).json()["result"]
    assert done["outcome"] == "UPDATED"
    t = _ticket()
    assert t["status"] == "MITIGATED" and t["root_cause"] == "Event field renamed in v2.14.0"
    assert t["actions_taken"] == ["Replayed 90 events", "Refunded 8 payments"]
    assert [e["note"] for e in t["timeline"]] == ["Ticket created", "Recovery executed"]
    assert t["timeline"][1]["by"] == "operator@example.com"

    repeat = _update(update_key="root-cause-found", add_actions=["Replayed 90 events", "Refunded 8 payments"],
                     status="MITIGATED", dry_run=False).json()["result"]
    assert repeat["outcome"] == "ALREADY_DONE"
    assert _ticket()["actions_taken"] == ["Replayed 90 events", "Refunded 8 payments"] and len(_ticket()["timeline"]) == 2

    _update(update_key="prevent-1", add_recommendations=["Add contract tests for event schemas"], dry_run=False)
    assert _ticket()["recommendations"] == ["Add contract tests for event schemas"] and len(_ticket()["timeline"]) == 3

    resolved = _update(update_key="all-verified", status="RESOLVED", note="Verified, all customers recovered", dry_run=False)
    assert resolved.status_code == 200 and _ticket()["status"] == "RESOLVED" and _ticket()["resolved_at"]
    back = _update(update_key="oops", status="OPEN", dry_run=False)
    assert back.status_code == 409 and "forward" in back.json()["detail"]
    assert _update(update_key="late-note", note="Post-mortem scheduled", dry_run=False).status_code == 200
    assert _ticket()["status"] == "RESOLVED" and len(_ticket()["timeline"]) == 5


def test_bad_input_is_explained_in_plain_language():
    empty = _update(update_key="nothing-to-do")
    assert empty.status_code == 422 and "nothing to update" in " ".join(empty.json()["detail"]["errors"])
    neither = client.post("/tools/call", json={"tool": "update_incident_report", "arguments": {"update_key": "abc", "note": "hi"}}, headers=_op())
    assert "provide incident_ref or incident_key" in " ".join(neither.json()["detail"]["errors"])
    assert _create(severity="SEV9").status_code == 422
    assert _create(impact={"amount_inr": "a lot"}).status_code == 422
    assert _update(update_key="whatever", status="DONE", note="x").status_code == 422
    missing = _update(ref="INC-9999", update_key="ghost", note="hello", dry_run=False)
    assert missing.status_code == 404 and "not found" in missing.json()["detail"]


def test_update_by_key_and_read_filters():
    by_key = client.post("/tools/call", json={"tool": "update_incident_report", "arguments": {
        "incident_key": "a-second-incident", "update_key": "by-key", "status": "MITIGATED", "dry_run": False}}, headers=_op())
    assert by_key.status_code == 200 and by_key.json()["result"]["incident_ref"] == "INC-0002"
    assert [t["incident_ref"] for t in _tickets(status="RESOLVED")["items"]] == ["INC-0001"]
    assert [t["incident_ref"] for t in _tickets(status="MITIGATED")["items"]] == ["INC-0002"]
    assert _tickets(severity="SEV1")["total"] == 2
    assert client.get("/incident-reports/INC-9999", headers=_op()).status_code == 404
    assert client.get("/incident-reports", params={"status": "DONE"}, headers=_op()).status_code == 422
    assert client.get("/incident-reports").status_code in (401, 403)


def test_reset_clears_tickets_and_numbering_restarts():
    assert _tickets()["total"] == 2
    _reset()
    assert _tickets()["total"] == 0
    assert _create(dry_run=False).json()["result"]["incident_ref"] == "INC-0001"
