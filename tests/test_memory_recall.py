import pytest
from fastapi.testclient import TestClient

from app.db.models import Lesson
from app.db.session import SessionLocal
from app.main import app
from app.rag import lessons as lesson_index

client = TestClient(app)
ALERT = "Customers report payment deducted but no order since 9:15"
DESCRIPTION = "Payments keep being captured while no orders are created"


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _op():
    return _headers("operator@example.com", "Operator12345")


def _admin():
    return _headers("admin@example.com", "Admin12345")


def _reset(clear_memory=False):
    assert client.post("/demo/reset", json={"confirm": True, "clear_memory": clear_memory}, headers=_admin()).status_code == 200


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    _reset(clear_memory=True)
    yield
    _reset(clear_memory=True)


def _investigate():
    """A run up to the plan: enough to see recall, ordering and scoring."""
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    assert client.get("/incidents/RUN-0001", headers=_op()).json()["status"] == "WAITING_APPROVAL"


def _events(*types):
    return [e for e in client.get("/incidents/RUN-0001/events", headers=_op()).json() if not types or e["type"] in types]


def _hypotheses():
    return client.get("/incidents/RUN-0001/hypotheses", headers=_op()).json()


def _complete():
    plan_hash = client.get("/incidents/RUN-0001/plan", headers=_op()).json()["hash"]
    client.post("/incidents/RUN-0001/approve", json={"plan_hash": plan_hash}, headers=_admin())
    client.post("/incidents/RUN-0001/execute", headers=_op())
    return client.post("/incidents/RUN-0001/finalize", headers=_op()).json()


def _add_lesson(lesson_id, cause_id, cause, tricky=None):
    with SessionLocal() as db:
        db.add(Lesson(lesson_id=lesson_id, run_id="RUN-0042", title=f"Earlier incident: {cause}", root_cause_id=cause_id,
                      root_cause=cause, signals=[ALERT, DESCRIPTION, "slow queries were logged on the orders database"],
                      what_fixed="Raised the database connection pool size", tricky=tricky or [], approved_by="admin@example.com",
                      outcome={"customers_recovered": 60}))
        db.commit()
    lesson_index.sync_lessons()


def test_an_empty_memory_means_investigating_from_scratch():
    _investigate()
    assert [e["type"] for e in _events("memory_recalled", "memory_empty")] == ["memory_empty"]
    recall = client.get("/incidents/RUN-0001", headers=_op()).json()["state"]["recall"]
    assert recall["matches"] == [] and recall["lead"] is None and DESCRIPTION in recall["query"]
    assert not any(h.get("recalled") for h in _hypotheses()["hypotheses"])
    call = client.get("/tool-calls", params={"run_id": "RUN-0001", "tool": "search_memory"}, headers=_op()).json()
    assert call["total"] == 1 and call["items"][0]["result_summary"] == "0 similar past incidents"


def test_the_finished_incident_becomes_a_lesson_the_next_run_recalls():
    first = _complete()
    assert first["memory"] == {"recalled": False, "note": "No similar past incident was in memory; this run started from scratch."}
    lesson = client.get("/memory/lessons", headers=_op()).json()["items"][0]
    assert lesson["lesson_id"] == "LSN-0001" and lesson["signals"][:2] == [ALERT, DESCRIPTION]

    _reset()                                                     # new incident data, memory kept
    _investigate()
    recalled = _events("memory_recalled")
    assert len(recalled) == 1 and recalled[0]["data"]["lesson_id"] == "LSN-0001" and recalled[0]["data"]["hypothesis_id"] == "H1"
    assert "I have seen something like this before: LSN-0001" in recalled[0]["message"]
    assert "every hypothesis is still checked" in recalled[0]["message"]
    h1 = next(h for h in _hypotheses()["hypotheses"] if h["id"] == "H1")
    assert h1["recalled_from"] == "LSN-0001" and h1["recall_outcome"] == "CONFIRMED" and h1["verdict"] == "SUPPORTED"
    assert len(_hypotheses()["hypotheses"]) == 5                  # all five were still tested

    rep = _complete()["memory"]
    assert rep["recalled"] and rep["lesson_id"] == "LSN-0001" and rep["outcome"] == "CONFIRMED" and rep["tested_first"] is True
    assert rep["recalled_cause"] == rep["actual_cause"] == "H1" and rep["score"] >= lesson_index.MIN_SCORE
    assert client.get("/memory/lessons", headers=_op()).json()["total"] == 2


def test_a_wrong_recalled_cause_changes_the_order_but_never_the_scores():
    _reset(clear_memory=True)
    _investigate()
    baseline = {h["id"]: (h["verdict"], h["confidence"], [c["name"] for c in h["evidence_for"]])
                for h in _hypotheses()["hypotheses"]}

    _reset(clear_memory=True)
    _add_lesson("LSN-0001", "H2", "A database slowdown stopped orders from being created",
                tricky=["the connection pool looked fine at first"])
    _investigate()
    hyps = _hypotheses()["hypotheses"]
    assert [h["id"] for h in hyps][0] == "H2" and hyps[0]["recalled"] is True                    # the lead is tested first
    assert hyps[0]["recall_outcome"] == "WRONG_THIS_TIME" and hyps[0]["verdict"] == "REJECTED"
    assert {h["id"]: (h["verdict"], h["confidence"], [c["name"] for c in h["evidence_for"]]) for h in hyps} == baseline
    assert _hypotheses()["root_cause"]["hypothesis_id"] == "H1"                                  # the evidence still decides

    msg = _events("memory_recalled")[0]["message"]
    assert "cause H2" in msg and "the connection pool looked fine at first" in msg
    tested = [e["message"] for e in _events("hypothesis_tested")]
    assert "recalled from LSN-0001, tested first: WRONG_THIS_TIME" in tested[0]

    calls = client.get("/tool-calls", params={"run_id": "RUN-0001", "limit": 200}, headers=_op()).json()["items"]
    validation = [c for c in reversed(calls) if c["tool"] == "search_logs" and c["arguments"].get("q")]
    assert validation[0]["arguments"]["q"] == "Slow query"                                        # H2's own check ran first

    memory = _complete()["memory"]
    assert memory["outcome"] == "WRONG_THIS_TIME" and memory["tested_first"] and memory["actual_cause"] == "H1"
    assert "wrong this time" in memory["note"] and "found anyway" in memory["note"]


def test_the_plan_is_built_from_todays_data_not_from_memory():
    plan = client.get("/incidents/RUN-0001/plan", headers=_op()).json()
    assert plan["totals"]["payments"] == 98 and plan["transform"] == "cartId_to_cart_id"      # unaffected by the H2 lesson


def test_recall_endpoint_scores_and_ignores_unrelated_questions():
    _reset(clear_memory=True)
    _add_lesson("LSN-0001", "H1", "The release changed the event format")
    hit = client.get("/memory/recall", params={"query": f"{ALERT}. {DESCRIPTION}"}, headers=_op()).json()
    assert hit["total"] == 1 and hit["items"][0]["lesson_id"] == "LSN-0001" and hit["items"][0]["score"] >= lesson_index.MIN_SCORE
    for unrelated in ("the marketing newsletter emails are delayed", "best pizza recipe"):
        assert client.get("/memory/recall", params={"query": unrelated}, headers=_op()).json()["total"] == 0
    assert client.get("/memory/recall", params={"query": "ab"}, headers=_op()).status_code == 422
    assert client.get("/memory/recall", params={"query": "orders missing", "top_k": 9}, headers=_op()).status_code == 422
    assert client.get("/memory/recall", params={"query": "orders missing"}).status_code in (401, 403)


def test_clearing_memory_clears_the_index_too():
    assert client.get("/memory/recall", params={"query": f"{ALERT}. {DESCRIPTION}"}, headers=_op()).json()["total"] == 1
    _reset()
    assert client.get("/memory/recall", params={"query": f"{ALERT}. {DESCRIPTION}"}, headers=_op()).json()["total"] == 1
    _reset(clear_memory=True)
    assert client.get("/memory/recall", params={"query": f"{ALERT}. {DESCRIPTION}"}, headers=_op()).json()["total"] == 0
    assert lesson_index._collection().count() == 0


def test_search_memory_is_a_read_tool_anyone_who_may_run_tools_can_use():
    tool = next(t for t in client.get("/tools", headers=_op()).json() if t["name"] == "search_memory")
    assert tool["kind"] == "read" and "never proves the cause" in tool["description"]
    email = "viewer-memory@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Memory Viewer", "password": "Passw0rd123"})
    body = {"tool": "search_memory", "arguments": {"query": "orders missing after payment"}}
    assert client.post("/tools/call", json=body, headers=_headers(email, "Passw0rd123")).status_code == 403
    assert client.post("/tools/call", json=body, headers=_op()).status_code == 200
