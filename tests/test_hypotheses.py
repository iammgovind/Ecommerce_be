import pytest
from fastapi.testclient import TestClient

from app.agent import hypotheses as hyp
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
def result():
    assert client.post("/incidents/start", json={"alert": ALERT}, headers=_op()).status_code == 202
    return client.get("/incidents/RUN-0001/hypotheses", headers=_op()).json()


def _by_id(result):
    return {h["id"]: h for h in result["hypotheses"]}


def test_the_release_is_the_only_supported_hypothesis(result):
    h = _by_id(result)
    assert list(h) == ["H1", "H2", "H3", "H4", "H5"]
    assert h["H1"]["verdict"] == "SUPPORTED" and h["H1"]["confidence"] == 1.0 and not h["H1"]["evidence_against"]
    assert all(h[i]["verdict"] == "REJECTED" for i in ("H2", "H3", "H4", "H5"))
    assert result["root_cause"]["hypothesis_id"] == "H1" and result["root_cause"]["runner_up_confidence"] < 0.4


def test_rejections_are_explained_with_specific_evidence(result):
    h = _by_id(result)
    against = {c["name"]: c["detail"] for c in h["H2"]["evidence_against"]}
    assert "09:38" in against["slowdown_began_before_the_first_failure"] and "09:15:04" in against["slowdown_began_before_the_first_failure"]
    assert "0 timeout errors" in against["failures_look_like_timeouts"]
    assert {c["name"] for c in h["H5"]["evidence_for"]} == {"a_timeout_was_reduced"}   # looked plausible, then failed
    assert "120 of 120" in {c["name"]: c["detail"] for c in h["H5"]["evidence_against"]}["failures_are_not_all_format_rejections"]
    assert "109 payments still captured" in h["H3"]["evidence_against"][1]["detail"]
    assert "events for" in h["H4"]["evidence_against"][0]["detail"]


def test_every_check_points_at_a_recorded_tool_call(result):
    calls = {c["id"] for c in client.get("/tool-calls", params={"run_id": "RUN-0001", "limit": 200}, headers=_op()).json()["items"]}
    ids = [c["call_id"] for h in result["hypotheses"] for c in h["evidence_for"] + h["evidence_against"]]
    assert ids and set(ids) <= calls


def test_past_incidents_are_checked_not_copied(result):
    p = {i["doc_id"]: i for i in result["past_incidents"]}
    assert p["INC-2025-031"]["relevance"] == "MATCH"
    assert p["INC-2025-044"]["relevance"] == "NOT_APPLICABLE" and "rejected that hypothesis" in p["INC-2025-044"]["reason"]
    assert all(i["relevance"] == "RELATED_PRACTICE" for d, i in p.items() if d not in ("INC-2025-031", "INC-2025-044"))


def test_timeline_has_the_new_events_and_the_run_completes():
    run = client.get("/incidents/RUN-0001", headers=_op()).json()
    assert run["status"] == "WAITING_APPROVAL" and run["current_step"] == "plan"
    events = client.get("/incidents/RUN-0001/events", headers=_op()).json()
    types = [e["type"] for e in events]
    assert types.count("hypothesis_tested") == 5 and types.count("root_cause_selected") == 1
    assert types.index("hypothesis_tested") < types.index("root_cause_selected") < types.index("awaiting_approval")
    assert client.get("/incidents/RUN-9999/hypotheses", headers=_op()).status_code == 404


def test_scoring_and_selection_rules():
    assert [hyp.verdict(c) for c in (1.0, 0.7, 0.5, 0.4, 0.0)] == ["SUPPORTED", "SUPPORTED", "INCONCLUSIVE", "REJECTED", "REJECTED"]
    h = lambda i, c: {"id": i, "statement": i, "confidence": c}  # noqa: E731
    assert hyp.select_root_cause([h("A", 1.0), h("B", 0.33)])["hypothesis_id"] == "A"
    assert hyp.select_root_cause([h("A", 0.67), h("B", 0.33)]) is None          # leader below the threshold
    assert hyp.select_root_cause([h("A", 0.8), h("B", 0.75)]) is None           # runner-up too close
    assert hyp.select_root_cause([h("A", 0.8)])["hypothesis_id"] == "A"


def test_no_clear_cause_gathers_more_then_stops_for_a_human(monkeypatch):
    _reset()
    monkeypatch.setattr(hyp, "select_root_cause", lambda hypotheses: None)
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    run = client.get("/incidents/RUN-0001", headers=_op()).json()
    assert run["status"] == "FAILED" and "needs a human" in run["error"]
    events = client.get("/incidents/RUN-0001/events", headers=_op()).json()
    types = [e["type"] for e in events]
    assert types.count("self_correction") == 1 and types.count("hypothesis_tested") == 10
    assert [e["step"] for e in events if e["type"] == "step_started"].count("gather_evidence") == 2
